"""Makes the tablet one more monitor of the PC, only through the USB cable.

The picture is the virtual monitor's, which is on the desktop only while the tablet shows it.
Without that driver, or with --output, it copies a corner of a real monitor.

The tablet reaches 127.0.0.1:4750 through `adb reverse`, so this never listens on the network.
The same tunnel carries the port where server.py answers the tablet through the cable.
"""
import argparse
import ctypes
import hmac
import os
import shutil
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import touch_input
import virtual_display

HERE = Path(__file__).resolve().parent
PORT = 4750
# Its own adb server: the usual one (5037) belongs to Android Studio and the console.
ADB_PORT = 5038
WIDTH, HEIGHT = 1280, 800
# Frames sent and not shown yet. Past this, the picture skips ahead instead of falling behind.
MAX_PENDING = 10
# What the tablet says is a number: a frame it showed or, with these bits, its fingers or that
# it received CHUNK more bytes.
TOUCH, CANCEL, RECEIVED = 0x80000000, 0x40000000, 0x10000000
# adb reads what we write in blocks of up to 4096 bytes and sends each one through the USB. If
# a shorter one is an exact multiple of 512 (a USB packet), the tablet never learns that it
# ended and the connection hangs. So everything goes in pieces of a multiple of 512 plus one:
# whatever adb joins, what is left over is never a multiple. And no more than WINDOW bytes are
# on their way, so that no piece is split for lack of room. With half of it, the picture slows
# down to 11 fps: the tablet takes its time to answer.
USB_PACKET = 512
PIECE = 7 * USB_PACKET + 1
CHUNK, WINDOW = 8192, 32768
# Should it hang anyway, the monitor turns off.
STALLED = 2.5
# Set while the tablet is a monitor: whoever uses it is at the PC, so nothing is asked there.
SHOWING = threading.Event()
_SESSION = {"stop": None}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
START = b"\0\0\0\1"


def say(message):
    if sys.stdout is not None:
        try:
            print(time.strftime("%H:%M:%S"), message, flush=True)
        except OSError:
            pass


def annexb_config(record):
    """The SPS and PPS of an avcC record, with start codes, and the NAL length size."""
    size = (record[4] & 3) + 1
    out = b""
    at = 5
    for mask in (0x1F, 0xFF):
        count = record[at] & mask
        at += 1
        for _ in range(count):
            length = int.from_bytes(record[at:at + 2], "big")
            out += START + record[at + 2:at + 2 + length]
            at += 2 + length
    return out, size


def annexb_frame(data, size):
    out = []
    at = 0
    while at + size <= len(data):
        length = int.from_bytes(data[at:at + size], "big")
        out += (START, data[at + size:at + size + length])
        at += size + length
    return b"".join(out)


def flv_frames(stream):
    """Yields ("config" | "key" | "delta", bytes). FLV gives each frame's size up front,
    so a frame is ready without waiting for the next one."""
    if len(stream.read(13)) < 13:
        return
    size = 4
    while True:
        head = stream.read(11)
        if len(head) < 11:
            return
        length = int.from_bytes(head[1:4], "big")
        data = stream.read(length)
        if len(data) < length or len(stream.read(4)) < 4:
            return
        if head[0] != 9 or length < 5 or data[0] & 0x0F != 7:
            continue
        if data[1] == 0:
            config, size = annexb_config(data[5:])
            yield "config", config
        elif data[1] == 1:
            yield ("key" if data[0] >> 4 == 1 else "delta"), annexb_frame(data[5:], size)


def picture(options):
    """The ddagrab output to show."""
    if options.output is not None:
        return options.output
    name = virtual_display.attach()
    index = virtual_display.output_index(name) if name else None
    if index is None:
        say("sin monitor virtual: se copia el primer monitor")
        return 0
    return index


def session_locked():
    """Whether the session is locked, also while the lock screen only shows the time: until a key
    is pressed, that is still on the user's desktop."""
    wts = ctypes.WinDLL("wtsapi32")
    wts.WTSQuerySessionInformationW.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    data, size = ctypes.c_void_p(), ctypes.c_ulong()
    # This server, this session, WTSSessionInfoEx.
    if not wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 25, ctypes.byref(data), ctypes.byref(size)):
        return False
    try:
        # Level, padding, session, state, flags (0: locked, 1: unlocked, -1: unknown).
        return size.value >= 20 and struct.unpack("<i4xIii", ctypes.string_at(data, 20))[3] == 0
    finally:
        wts.WTSFreeMemory(data)


def locked():
    """Whether Windows shows its lock screen (or an administrator prompt) and not the desktop."""
    if session_locked():
        return True
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    desktop = user32.OpenInputDesktop(0, False, 1)
    if not desktop:
        return True
    name = ctypes.create_unicode_buffer(64)
    user32.GetUserObjectInformationW(ctypes.c_void_p(desktop), 2, name, ctypes.sizeof(name), None)
    user32.CloseDesktop(ctypes.c_void_p(desktop))
    return name.value != "Default"


def unplug():
    """Takes the virtual monitor out of the desktop, so no window stays where nobody sees it."""
    if virtual_display.detach():
        say("monitor virtual desconectado de Windows")


def hang_up():
    """The cable is gone: ends the video without waiting for the socket to notice."""
    stop = _SESSION["stop"]
    if stop is not None:
        stop.set()


def ffmpeg_command(options, output):
    grab = (f"ddagrab=output_idx={output}:framerate={options.fps}"
            f":video_size={WIDTH}x{HEIGHT}:offset_x={options.x}:offset_y={options.y}")
    rate = f"{options.mbps}M"
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", grab,
            "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-profile:v", "baseline",
            "-bf", "0", "-rc", "cbr", "-b:v", rate, "-maxrate", rate, "-bufsize", "1M",
            "-g", str(options.fps), "-delay", "0", "-zerolatency", "1",
            "-flush_packets", "1", "-f", "flv", "-"]


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.sent = {}
        self.delays = []
        self.skipped = 0

    def pending(self):
        with self.lock:
            return len(self.sent)

    def stalled(self):
        """Whether the tablet stopped saying what it shows."""
        with self.lock:
            return bool(self.sent) and time.perf_counter() - min(self.sent.values()) > STALLED

    def forget(self):
        with self.lock:
            self.sent.clear()

    def send(self, number):
        with self.lock:
            self.sent[number] = time.perf_counter()

    def shown(self, number):
        now = time.perf_counter()
        with self.lock:
            at = self.sent.get(number)
            for old in [n for n in self.sent if n <= number]:
                del self.sent[old]
            if at is not None:
                self.delays.append((now - at) * 1000)

    def take(self):
        with self.lock:
            delays, self.delays = self.delays, []
            skipped, self.skipped = self.skipped, 0
        return delays, skipped


def padding(size):
    """How many bytes to add to this many so that, sent in pieces, none hangs the connection."""
    left = size % PIECE
    return (1 - left) % USB_PACKET if left else 0


def packet(data=b"", number=0, config=False):
    """Length, frame number, whether it is the configuration, padding; the data; the padding."""
    extra = padding(struct.calcsize(">IIBH") + len(data))
    return struct.pack(">IIBH", len(data), number, config, extra) + data + bytes(extra)


class Pipe:
    """Sends to the tablet at the pace it receives."""

    def __init__(self, sock):
        self.sock = sock
        self.changed = threading.Condition()
        self.on_the_way = 0
        self.closed = False

    def send(self, data):
        for at in range(0, len(data), PIECE):
            part = data[at:at + PIECE]
            with self.changed:
                if not self.changed.wait_for(
                        lambda: self.closed or self.on_the_way + len(part) <= WINDOW, STALLED):
                    raise OSError("la tablet no recibe")
                if self.closed:
                    raise OSError("conexión terminada")
                self.on_the_way += len(part)
            self.sock.sendall(part)

    def received(self):
        with self.changed:
            self.on_the_way -= CHUNK
            self.changed.notify_all()

    def close(self):
        with self.changed:
            self.closed = True
            self.changed.notify_all()


def report(stats, stop):
    last = time.perf_counter()
    while not stop.wait(10):
        now = time.perf_counter()
        delays, skipped = stats.take()
        fps = len(delays) / (now - last)
        last = now
        if len(delays) < 2:
            say(f"video: {len(delays)} cuadros en 10 s, {skipped} salteados")
            continue
        p95 = statistics.quantiles(delays, n=20)[-1]
        say(f"video: {fps:.1f} fps, retraso {statistics.median(delays):.0f} ms "
            f"(p95 {p95:.0f}, max {max(delays):.0f}), {skipped} salteados")


def tablet_messages(buffer):
    """The complete messages in the buffer, and what is left of it: a frame number, "cancel",
    or the fingers down now as [(id, x, y)]."""
    found = []
    while len(buffer) >= 4:
        head = int.from_bytes(buffer[:4], "big")
        if not head & TOUCH:
            found.append(head)
            buffer = buffer[4:]
            continue
        size = 4 + 4 * (head & 0xF)
        if len(buffer) < size:
            break
        # Each finger: 4 bits of id, then 12 of x and 12 of y.
        fingers = [int.from_bytes(buffer[at:at + 4], "big") for at in range(4, size, 4)]
        found.append("cancel" if head & CANCEL else "received" if head & RECEIVED else
                     [(value >> 24 & 0xF, value >> 12 & 0xFFF, value & 0xFFF) for value in fingers])
        buffer = buffer[size:]
    return found, buffer


def read_line(sock, limit=256):
    line = b""
    while not line.endswith(b"\n") and len(line) < limit:
        byte = sock.recv(1)
        if not byte:
            break
        line += byte
    return line.strip()


def send_video(pipe, options, stats, stop, number, on_picture):
    """One run of ffmpeg. Returns the last frame number."""
    grabber = subprocess.Popen(ffmpeg_command(options, picture(options)), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, creationflags=NO_WINDOW)
    done = threading.Event()

    def watch():
        while not done.wait(0.1):
            if stop.is_set() or locked():
                break
        grabber.kill()

    threading.Thread(target=watch, daemon=True).start()
    waiting = False
    try:
        for kind, data in flv_frames(grabber.stdout):
            if kind != "config":
                if stats.pending() >= MAX_PENDING:
                    waiting = True
                if waiting and (kind != "key" or stats.pending() >= MAX_PENDING):
                    stats.skipped += 1
                    continue
                waiting = False
                number += 1
                stats.send(number)
                on_picture()
            pipe.send(packet(data, number, kind == "config"))
    finally:
        done.set()
        grabber.kill()
        grabber.wait()
        grabber.stdout.close()
    return number


def serve(sock, options, key, on_show=None):
    sock.settimeout(STALLED)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    if not hmac.compare_digest(read_line(sock), b"glitch-monitor " + key):
        say("conexión rechazada: clave incorrecta")
        return
    say("tablet conectada, empieza el video")
    stats, stop, pipe = Stats(), threading.Event(), Pipe(sock)
    # The copy of a real monitor is only to look at.
    touch = touch_input.TouchScreen() if options.output is None else None

    def watchdog():
        while not stop.wait(0.5):
            if stats.stalled():
                say("la conexión se trabó")
                stop.set()

    def listen_tablet():
        buffer = b""
        try:
            while not stop.is_set():
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    break
                buffer += data
                found, buffer = tablet_messages(buffer)
                for message in found:
                    if message == "received":
                        pipe.received()
                    elif isinstance(message, int):
                        stats.shown(message)
                    elif touch and message == "cancel":
                        touch.cancel()
                    elif touch:
                        touch.show(message)
        except OSError:
            pass
        stop.set()
        pipe.close()

    threading.Thread(target=listen_tablet, daemon=True).start()
    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=report, args=(stats, stop), daemon=True).start()
    _SESSION["stop"] = stop
    number = 0

    def on_picture():
        if not SHOWING.is_set():
            SHOWING.set()
            if on_show:
                on_show()

    try:
        while not stop.is_set():
            if not locked():
                number = send_video(pipe, options, stats, stop, number, on_picture)
            # The PC is locked or its screens changed. The tablet stays connected, with an empty
            # packet a second, and is Glitch again until there is a picture.
            SHOWING.clear()
            if not stop.wait(1):
                stats.forget()
                pipe.send(packet())
    except OSError as error:
        say(f"se cortó el envío: {error}")
    finally:
        stop.set()
        _SESSION["stop"] = None
        SHOWING.clear()
        if touch:
            touch.close()
        unplug()
        say(f"video terminado tras {number} cuadros")


def find_adb():
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe"
    return str(local) if local.exists() else shutil.which("adb")


def adb(path, *args):
    # The tablet's 2014 LG driver is not WinUSB; without ADB_USB_LEGACY adb does not list it.
    env = dict(os.environ, ADB_USB_LEGACY="1", ANDROID_ADB_SERVER_PORT=str(ADB_PORT))
    try:
        # No pipes: the server that adb leaves running would keep them open.
        done = subprocess.run([path, *args], env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=20, creationflags=NO_WINDOW)
        return done.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def usb_unauthorized(listing):
    return any(words[1:2] == ["unauthorized"] and ":" not in words[0]
               for words in map(str.split, listing.splitlines()))


def usb_connection(listing):
    """The transport id of the tablet on the cable, from `adb devices -l`. It changes on every
    reconnection. Network devices are named ip:port."""
    for line in listing.splitlines():
        words = line.split()
        if len(words) > 2 and words[1] == "device" and ":" not in words[0]:
            for word in words[2:]:
                if word.startswith("transport_id:"):
                    return word.split(":", 1)[1]
    return None


def device_lists(sock):
    """What `adb devices -l` would say, each time it changes."""
    request = b"host:track-devices-l"
    sock.sendall(b"%04x" % len(request) + request)
    stream = sock.makefile("rb")
    if stream.read(4) != b"OKAY":
        return
    while True:
        size = stream.read(4)
        if len(size) < 4:
            return
        yield stream.read(int(size, 16)).decode("utf-8", "replace")


def open_tunnel(path, transport, ports):
    return all(adb(path, "-t", transport, "reverse", f"tcp:{port}", f"tcp:{port}") for port in ports)


def keep_tunnel(path, ports):
    """Opens the cable tunnel on every new connection, and logs each cut.

    Never ask the tablet with `adb reverse --list`: with a tunnel open, Android 5.0.2's adbd crashes."""
    current, cuts, since, restarted = None, 0, time.time(), -60.0
    while True:
        adb(path, "start-server")
        pause = 5
        try:
            with socket.create_connection(("127.0.0.1", ADB_PORT), timeout=5) as sock:
                sock.settimeout(None)
                for listing in device_lists(sock):
                    # After a reconnection adb can stay "unauthorized" with the key accepted long
                    # ago: a new server gets in. At most once a minute, as it may be a new PC.
                    stuck = usb_unauthorized(listing) and time.monotonic() - restarted > 60
                    sock.settimeout(3 if stuck else None)
                    found = usb_connection(listing)
                    if found == current:
                        continue
                    if current:
                        cuts += 1
                        say(f"cable: se cortó tras {time.time() - since:.0f} s (corte {cuts})")
                        hang_up()
                    current, since = None, time.time()
                    for _ in range(3 if found else 0):
                        if open_tunnel(path, found, ports):
                            current = found
                            say("cable: conectado")
                            break
                        time.sleep(1)
        except socket.timeout:
            restarted, pause = time.monotonic(), 1
            say("cable: la tablet no autoriza, se reinicia adb")
            adb(path, "kill-server")
        except (OSError, ValueError):
            pass
        # Without adb there is no tunnel either.
        hang_up()
        current = None
        time.sleep(pause)


def listen(server, options, key, on_show=None):
    say(f"esperando a la tablet en 127.0.0.1:{PORT}")
    # Windows brings the virtual monitor back at startup.
    unplug()
    while True:
        sock, _ = server.accept()
        with sock:
            try:
                serve(sock, options, key, on_show)
            except OSError as error:
                say(f"conexión perdida: {error}")


def start(key, on_show=None, ports=()):
    """With Glitch's server, whose ports for the cable go through the same tunnel. Without adb
    there is only Wi-Fi, and without ffmpeg there is just no extra monitor."""
    path = find_adb()
    if not path:
        say("cable: falta adb")
        return
    server = None
    if shutil.which("ffmpeg"):
        try:
            server = socket.create_server(("127.0.0.1", PORT))
        except OSError as error:
            say(f"monitor: {error}")
    else:
        say("monitor: falta ffmpeg")
    if server:
        ports = (*ports, PORT)
        threading.Thread(target=listen, args=(server, arguments([]), key.encode("utf-8"), on_show),
                         name="monitor", daemon=True).start()
    if ports:
        threading.Thread(target=keep_tunnel, args=(path, ports), name="cable", daemon=True).start()


def arguments(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=int)
    parser.add_argument("--x", type=int, default=0)
    parser.add_argument("--y", type=int, default=0)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--mbps", type=int, default=8)
    parser.add_argument("--key-file", type=Path, default=HERE / ".glitch-key")
    return parser.parse_args(argv)


def main():
    options = arguments()
    key = options.key_file.read_text(encoding="utf-8").strip().encode()
    path = find_adb()
    if len(key) < 16 or not path or not shutil.which("ffmpeg"):
        say("falta la clave, adb o ffmpeg")
        return 1
    server = socket.create_server(("127.0.0.1", PORT))
    threading.Thread(target=keep_tunnel, args=(path, (PORT,)), name="cable", daemon=True).start()
    listen(server, options, key)


if __name__ == "__main__":
    sys.exit(main())
