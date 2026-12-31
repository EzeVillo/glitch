import ctypes
import io
import socket
import struct
import threading
import unittest
from unittest import mock

import monitor
import touch_input
import virtual_display


def tag(kind, body):
    return bytes([kind]) + len(body).to_bytes(3, "big") + bytes(7) + body + bytes(4)


SPS, PPS = b"\x67sps", b"\x68pp"
RECORD = (bytes([1, 66, 0, 31, 0xFF, 0xE1]) + len(SPS).to_bytes(2, "big") + SPS
          + bytes([1]) + len(PPS).to_bytes(2, "big") + PPS)


class FlvTest(unittest.TestCase):
    def frames(self, *tags):
        return list(monitor.flv_frames(io.BytesIO(bytes(13) + b"".join(tags))))

    def test_config_and_frames(self):
        nal = lambda data: len(data).to_bytes(4, "big") + data
        found = self.frames(
            tag(18, b"metadata"),
            tag(9, b"\x17\x00\0\0\0" + RECORD),
            tag(9, b"\x17\x01\0\0\0" + nal(b"\x65a") + nal(b"\x65b")),
            tag(9, b"\x27\x01\0\0\0" + nal(b"\x41c")))
        start = monitor.START
        self.assertEqual(found, [
            ("config", start + SPS + start + PPS),
            ("key", start + b"\x65a" + start + b"\x65b"),
            ("delta", start + b"\x41c")])

    def test_cut_stream_ends(self):
        self.assertEqual(self.frames(tag(9, b"\x27\x01\0\0\0" + bytes(20))[:-10]), [])


class StatsTest(unittest.TestCase):
    def test_a_shown_frame_clears_the_older_ones(self):
        stats = monitor.Stats()
        for number in (1, 2, 3):
            stats.send(number)
        stats.shown(2)
        self.assertEqual(stats.pending(), 1)
        self.assertEqual(len(stats.take()[0]), 1)


class UsbTest(unittest.TestCase):
    def test_only_an_authorized_tablet_on_the_cable(self):
        head = "List of devices attached\n"
        self.assertIsNone(monitor.usb_connection(head + "192.168.0.9:3222 device transport_id:1\n"))
        self.assertIsNone(monitor.usb_connection(head + "LGV4 unauthorized transport_id:2\n"))
        self.assertEqual(monitor.usb_connection(
            head + "192.168.0.9:3222 device transport_id:1\nLGV4 device product:x transport_id:3\n"), "3")

    def test_unauthorized_only_counts_on_the_cable(self):
        self.assertTrue(monitor.usb_unauthorized("LGV4 unauthorized transport_id:2\n"))
        self.assertFalse(monitor.usb_unauthorized("192.168.0.9:3222 unauthorized\nLGV4 device x\n\n"))


class PipeTest(unittest.TestCase):
    def test_adb_never_gets_a_short_multiple_of_a_usb_packet(self):
        for size in range(0, 9000):
            data = monitor.packet(bytes(size), 5, True)
            length, number, config, padding = struct.unpack(">IIBH", data[:11])
            self.assertEqual((length, number, config, len(data)), (size, 5, 1, 11 + size + padding))
            pieces = [len(data[at:at + monitor.PIECE]) for at in range(0, len(data), monitor.PIECE)]
            self.assertEqual({piece % 512 for piece in pieces}, {1})
            # However many of them adb finds together, it takes 4096 at a time and the rest.
            waiting = 0
            for piece in pieces:
                waiting += piece
                self.assertNotEqual(waiting % 4096 % 512, 0)

    def test_never_more_than_the_window_on_its_way(self):
        ours, tablet = socket.socketpair()
        with ours, tablet:
            tablet.settimeout(0.1)
            pipe = monitor.Pipe(ours)
            data = monitor.packet(bytes(range(256)) * 160)
            sender = threading.Thread(target=pipe.send, args=(data,), daemon=True)
            sender.start()
            got, confirmed = b"", 0
            while len(got) < len(data):
                try:
                    got += tablet.recv(65536)
                    self.assertLessEqual(len(got) - confirmed, monitor.WINDOW)
                except socket.timeout:
                    # It waits for an answer.
                    pipe.received()
                    confirmed += monitor.CHUNK
            sender.join(1)
            self.assertEqual(got, data)

    def test_the_end_frees_a_sender(self):
        ours, tablet = socket.socketpair()
        with ours, tablet:
            pipe = monitor.Pipe(ours)
            pipe.close()
            with self.assertRaises(OSError):
                pipe.send(b"x")


class TunnelTest(unittest.TestCase):
    def test_every_port_or_it_is_not_open(self):
        opened = []

        def adb(path, *args):
            opened.append(args)
            return args[-1] != "tcp:3"

        with mock.patch.object(monitor, "adb", adb):
            self.assertTrue(monitor.open_tunnel("adb", "7", (1, 2)))
            self.assertFalse(monitor.open_tunnel("adb", "7", (1, 3)))
        self.assertEqual(opened[1], ("-t", "7", "reverse", "tcp:2", "tcp:2"))

    def start(self, ffmpeg, ports):
        with mock.patch.object(monitor, "find_adb", lambda: "adb"), \
                mock.patch.object(monitor.shutil, "which", lambda name: ffmpeg), \
                mock.patch.object(monitor, "say", lambda text: None), \
                mock.patch.object(monitor.socket, "create_server"), \
                mock.patch.object(monitor, "listen"), \
                mock.patch.object(monitor, "keep_tunnel") as tunnel:
            monitor.start("k" * 20, ports=ports)
            return tunnel.call_args and tunnel.call_args[0][1]

    def test_the_cable_does_not_need_the_extra_monitor(self):
        self.assertEqual(self.start("ffmpeg", (4751,)), (4751, monitor.PORT))
        self.assertEqual(self.start(None, (4751,)), (4751,))
        self.assertIsNone(self.start(None, ()))


class LockTest(unittest.TestCase):
    def test_the_lock_screen_counts_before_a_key_is_pressed(self):
        with mock.patch.object(monitor, "session_locked", lambda: True):
            self.assertTrue(monitor.locked())


class StallTest(unittest.TestCase):
    def test_frames_never_shown(self):
        stats = monitor.Stats()
        self.assertFalse(stats.stalled())
        stats.send(1)
        self.assertFalse(stats.stalled())
        stats.sent[1] -= monitor.STALLED + 1
        self.assertTrue(stats.stalled())
        stats.shown(1)
        self.assertFalse(stats.stalled())


class TrackTest(unittest.TestCase):
    def test_each_list_until_adb_closes(self):
        ours, adb = socket.socketpair()
        with ours, adb:
            adb.sendall(b"OKAY" + b"0004" + b"one\n" + b"0000")
            adb.shutdown(socket.SHUT_WR)
            self.assertEqual(list(monitor.device_lists(ours)), ["one\n", ""])
            self.assertEqual(adb.recv(64), b"0014host:track-devices-l")


def screen(x, y, adapter="GPU", attached=True):
    return {"adapter": adapter, "attached": attached, "x": x, "y": y, "width": 1920, "height": 1080}


class PlaceTest(unittest.TestCase):
    screens = [screen(-1920, 0), screen(0, 0), screen(0, 0, attached=False),
               screen(5000, 0, virtual_display.ADAPTER)]

    def test_right_of_the_others_by_default(self):
        self.assertEqual(virtual_display.place(self.screens, None), (1920, 0))

    def test_where_it_was_left(self):
        self.assertEqual(virtual_display.place(self.screens, (300, 1080)), (300, 1080))

    def test_not_where_a_monitor_is_gone(self):
        self.assertEqual(virtual_display.place(self.screens, (3840, 0)), (1920, 0))


class ServeTest(unittest.TestCase):
    """The PC's side of a session, with a fake ffmpeg run and virtual monitor."""

    def setUp(self):
        self.calls = []
        self.lock = threading.Event()
        self.tablet, self.pc = socket.socketpair()
        self.addCleanup(self.tablet.close)
        self.addCleanup(self.pc.close)
        for name, fake in [("unplug", lambda: self.calls.append("unplug")),
                           ("send_video", self.video), ("say", lambda text: None),
                           ("locked", lambda: self.lock.is_set())]:
            patch = mock.patch.object(monitor, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def video(self, sock, options, stats, stop, number, on_picture):
        self.calls.append("video")
        on_picture()
        stop.wait(5)
        return number

    def start(self, key=b"k" * 20):
        thread = threading.Thread(target=monitor.serve, args=(
            self.pc, mock.Mock(output=0), b"k" * 20, lambda: self.calls.append("show")), daemon=True)
        thread.start()
        self.tablet.sendall(b"glitch-monitor " + key + b"\n")
        return thread

    def ends(self, thread):
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(monitor.SHOWING.is_set())

    def test_turned_off_from_the_tablet(self):
        thread = self.start()
        self.assertTrue(monitor.SHOWING.wait(2))
        self.tablet.close()
        self.ends(thread)
        self.assertEqual(self.calls, ["video", "show", "unplug"])

    def test_a_locked_pc_gives_the_tablet_back_to_glitch(self):
        self.lock.set()
        thread = self.start()
        self.assertEqual(self.tablet.recv(4096), monitor.packet())
        self.assertFalse(monitor.SHOWING.is_set())
        self.assertEqual(self.calls, [])
        self.lock.clear()
        self.assertTrue(monitor.SHOWING.wait(3))
        self.tablet.close()
        self.ends(thread)
        self.assertEqual(self.calls, ["video", "show", "unplug"])

    def test_without_the_cable_it_ends_at_once(self):
        thread = self.start()
        self.assertTrue(monitor.SHOWING.wait(2))
        monitor.hang_up()
        self.ends(thread)
        self.assertEqual(self.calls[-1], "unplug")

    def test_a_wrong_key_gets_nothing(self):
        self.ends(self.start(b"x" * 20))
        self.assertEqual(self.calls, [])


class TouchTest(unittest.TestCase):
    def test_messages_from_the_tablet(self):
        finger = lambda number, x, y: (number << 24 | x << 12 | y).to_bytes(4, "big")
        two = (monitor.TOUCH | 2).to_bytes(4, "big") + finger(0, 1279, 799) + finger(1, 5, 6)
        data = (7).to_bytes(4, "big") + two + (monitor.TOUCH | monitor.CANCEL).to_bytes(4, "big")
        self.assertEqual(monitor.tablet_messages(data + two[:7]),
                         ([7, [(0, 1279, 799), (1, 5, 6)], "cancel"], two[:7]))

    def session(self, *frames, area=(1920, 0, 1280, 800), accepted=True):
        sent = []

        class Output:
            def inject(self, changes):
                sent.extend(changes)
                return accepted

        screen = touch_input.TouchScreen(lambda: area, Output)
        for frame in frames:
            screen.show(frame)
        screen.close()
        return sent

    def test_a_tap_on_the_virtual_monitor(self):
        held = touch_input.IN_RANGE | touch_input.IN_CONTACT
        self.assertEqual(self.session([(0, 100, 50)], [(0, 110, 50)], []), [
            (0, 2020, 50, touch_input.DOWN | held),
            (0, 2030, 50, touch_input.UPDATE | held),
            (0, 2030, 50, touch_input.UP)])

    def test_the_end_lifts_what_was_pressed(self):
        self.assertEqual(self.session([(0, 9999, 50)])[-1],
                         (0, 3199, 50, touch_input.UP | touch_input.CANCELED))

    def test_nothing_without_the_virtual_monitor(self):
        self.assertEqual(self.session([(0, 1, 1)], [], area=None), [])

    def test_the_structure_windows_expects(self):
        self.assertEqual(ctypes.sizeof(touch_input.TouchInfo), 144)


if __name__ == "__main__":
    unittest.main()
