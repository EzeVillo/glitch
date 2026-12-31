"""Fingers on the tablet become a touch screen on the virtual monitor."""
import ctypes
import queue
import threading
from ctypes import wintypes

import virtual_display

MAX_FINGERS = 10
# Windows drops a finger that says nothing for a while, even if it is just held still.
REFRESH = 0.05

PT_TOUCH = 2
IN_RANGE, IN_CONTACT, CANCELED = 0x2, 0x4, 0x8000
DOWN, UPDATE, UP = 0x10000, 0x20000, 0x40000
MASK_AREA_ANGLE_PRESSURE = 0x7
FEEDBACK_DEFAULT = 1
PER_MONITOR_AWARE_V2 = -4


class PointerInfo(ctypes.Structure):
    _fields_ = [("pointerType", wintypes.DWORD), ("pointerId", wintypes.UINT), ("frameId", wintypes.UINT),
                ("pointerFlags", ctypes.c_int), ("sourceDevice", wintypes.HANDLE), ("hwndTarget", wintypes.HWND),
                ("pixel", wintypes.POINT), ("himetric", wintypes.POINT), ("pixelRaw", wintypes.POINT),
                ("himetricRaw", wintypes.POINT), ("time", wintypes.DWORD), ("historyCount", wintypes.UINT),
                ("inputData", ctypes.c_int), ("keyStates", wintypes.DWORD),
                ("performanceCount", ctypes.c_uint64), ("buttonChange", ctypes.c_int)]


class TouchInfo(ctypes.Structure):
    _fields_ = [("pointer", PointerInfo), ("touchFlags", ctypes.c_int), ("touchMask", ctypes.c_int),
                ("contact", wintypes.RECT), ("contactRaw", wintypes.RECT),
                ("orientation", wintypes.UINT), ("pressure", wintypes.UINT)]


def step(before, now):
    """What changed between two sets of fingers {id: (x, y)}: [(id, x, y, flags)]."""
    changes = [(finger, x, y, (UPDATE if finger in before else DOWN) | IN_RANGE | IN_CONTACT)
               for finger, (x, y) in now.items()]
    changes += [(finger, x, y, UP) for finger, (x, y) in before.items() if finger not in now]
    return changes


def inside(area, x, y):
    left, top, width, height = area
    return left + min(max(x, 0), width - 1), top + min(max(y, 0), height - 1)


def monitor_area():
    item = virtual_display.find(virtual_display.displays())
    if item is None or not item["attached"]:
        return None
    return item["x"], item["y"], item["width"], item["height"]


class Windows:
    """Windows' touch injection. All the calls must come from one thread."""

    def __init__(self):
        self.api = ctypes.WinDLL("user32", use_last_error=True)
        # In real pixels, whatever the scale of each monitor.
        self.api.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        self.api.SetThreadDpiAwarenessContext(PER_MONITOR_AWARE_V2)
        self.ready = bool(self.api.InitializeTouchInjection(MAX_FINGERS, FEEDBACK_DEFAULT))

    def inject(self, changes):
        if not self.ready or not changes:
            return False
        touches = (TouchInfo * len(changes))()
        for touch, (finger, x, y, flags) in zip(touches, changes):
            touch.pointer.pointerType = PT_TOUCH
            touch.pointer.pointerId = finger
            touch.pointer.pointerFlags = flags
            touch.pointer.pixel = wintypes.POINT(x, y)
            touch.touchMask = MASK_AREA_ANGLE_PRESSURE
            touch.contact = wintypes.RECT(x - 2, y - 2, x + 2, y + 2)
            touch.orientation = 90
            touch.pressure = 512
        return bool(self.api.InjectTouchInput(len(changes), touches))


class TouchScreen:
    """One session's fingers. `close` lifts them all, so nothing stays pressed."""

    def __init__(self, area=monitor_area, output=Windows):
        self.frames = queue.Queue()
        self.area = area
        self.output = output
        self.thread = threading.Thread(target=self.run, name="monitor-touch", daemon=True)
        self.thread.start()

    def show(self, fingers):
        """The fingers on the tablet now: [(id, x, y)]."""
        self.frames.put(fingers)

    def cancel(self):
        self.frames.put("cancel")

    def close(self):
        self.frames.put(None)
        self.thread.join(1)

    def run(self):
        output = self.output()
        down, area = {}, None
        while True:
            try:
                frame = self.frames.get(timeout=REFRESH if down else None)
            except queue.Empty:
                frame = [(finger, None, None) for finger in down]
            if frame is None or frame == "cancel":
                output.inject([(finger, x, y, UP | CANCELED) for finger, (x, y) in down.items()])
                down = {}
                if frame is None:
                    return
                continue
            if not down:
                # The monitor may have been moved in the Windows settings.
                area = self.area() if frame else None
            if area is None:
                continue
            now = {}
            for finger, x, y in frame[:MAX_FINGERS]:
                now[finger] = down[finger] if x is None else inside(area, x, y)
            # Refused (the PC is locked, or an administrator's window): start over.
            down = now if output.inject(step(down, now)) else {}
