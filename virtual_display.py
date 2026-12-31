"""The virtual monitor the tablet shows: find it, and plug it into the Windows desktop or out of it."""
import ctypes
import json
import sys
import time
from ctypes import wintypes
from pathlib import Path

ADAPTER = "Virtual Display Driver"
WIDTH, HEIGHT = 1280, 800
# Where the user left it in the Windows display settings.
POSITION_FILE = Path(__file__).resolve().parent / "monitor-position.json"

ATTACHED, PRIMARY = 0x1, 0x4
CURRENT = -1
DM_POSITION, DM_WIDTH, DM_HEIGHT, DM_FREQUENCY = 0x20, 0x80000, 0x100000, 0x400000
UPDATE_REGISTRY, NO_RESET = 0x1, 0x10000000


class DisplayDevice(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("name", wintypes.WCHAR * 32), ("text", wintypes.WCHAR * 128),
                ("flags", wintypes.DWORD), ("id", wintypes.WCHAR * 128), ("key", wintypes.WCHAR * 128)]


class DevMode(ctypes.Structure):
    _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                ("x", wintypes.LONG), ("y", wintypes.LONG), ("dmDisplayOrientation", wintypes.DWORD),
                ("dmDisplayFixedOutput", wintypes.DWORD), ("dmColor", wintypes.SHORT),
                ("dmDuplex", wintypes.SHORT), ("dmYResolution", wintypes.SHORT),
                ("dmTTOption", wintypes.SHORT), ("dmCollate", wintypes.SHORT),
                ("dmFormName", wintypes.WCHAR * 32), ("dmLogPixels", wintypes.WORD),
                ("dmBitsPerPel", wintypes.DWORD), ("width", wintypes.DWORD), ("height", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD), ("frequency", wintypes.DWORD),
                ("rest", wintypes.DWORD * 8)]


def user32():
    return ctypes.WinDLL("user32", use_last_error=True)


def displays():
    """Every display output of the PC, attached to the desktop or not."""
    api, found, index = user32(), [], 0
    while True:
        device = DisplayDevice(cb=ctypes.sizeof(DisplayDevice))
        if not api.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
            return found
        index += 1
        mode = DevMode(dmSize=ctypes.sizeof(DevMode))
        attached = bool(device.flags & ATTACHED)
        if attached:
            api.EnumDisplaySettingsW(device.name, CURRENT, ctypes.byref(mode))
        found.append({"name": device.name, "adapter": device.text, "attached": attached,
                      "primary": bool(device.flags & PRIMARY), "x": mode.x, "y": mode.y,
                      "width": mode.width, "height": mode.height, "hz": mode.frequency})


def find(found):
    return next((item for item in found if item["adapter"] == ADAPTER), None)


def place(found, saved):
    """The saved position if it still touches another monitor; if not, right of them all."""
    others = [item for item in found if item["attached"] and item["adapter"] != ADAPTER]
    if saved:
        x, y = saved
        for item in others:
            across = x <= item["x"] + item["width"] and item["x"] <= x + WIDTH
            down = y <= item["y"] + item["height"] and item["y"] <= y + HEIGHT
            if across and down:
                return x, y
    last = max(others, key=lambda item: item["x"] + item["width"], default=None)
    return (last["x"] + last["width"], last["y"]) if last else (0, 0)


def saved_position():
    try:
        x, y = json.loads(POSITION_FILE.read_text(encoding="utf-8"))
        return int(x), int(y)
    except (OSError, ValueError, TypeError):
        return None


def change(name, x, y, width, height):
    mode = DevMode(dmSize=ctypes.sizeof(DevMode), x=x, y=y, width=width, height=height, frequency=60)
    mode.dmFields = DM_POSITION | DM_WIDTH | DM_HEIGHT | (DM_FREQUENCY if width else 0)
    api = user32()
    if api.ChangeDisplaySettingsExW(name, ctypes.byref(mode), None, UPDATE_REGISTRY | NO_RESET, None):
        return False
    return api.ChangeDisplaySettingsExW(None, None, None, 0, None) == 0


def attach():
    """Adds the virtual monitor to the desktop. Its display name, or None without the driver."""
    found = displays()
    item = find(found)
    if item is None:
        return None
    if not item["attached"]:
        x, y = place(found, saved_position())
        if not change(item["name"], x, y, WIDTH, HEIGHT):
            return None
    return item["name"]


def detach():
    """Takes it out of the desktop: Windows moves its windows to the other monitors."""
    found = displays()
    item = find(found)
    # Never the only monitor, nor the primary one.
    if item is None or not item["attached"] or item["primary"]:
        return False
    try:
        POSITION_FILE.write_text(json.dumps([item["x"], item["y"]]), encoding="utf-8")
    except OSError:
        pass
    return change(item["name"], 0, 0, 0, 0)


class OutputDesc(ctypes.Structure):
    _fields_ = [("name", wintypes.WCHAR * 32), ("area", wintypes.RECT), ("attached", wintypes.BOOL),
                ("rotation", ctypes.c_int), ("monitor", ctypes.c_void_p)]


def _method(item, index, *types):
    table = ctypes.cast(item, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[index])


def _release(item):
    _method(item, 2)(item)


def dxgi_outputs():
    """Display names in the order ffmpeg's ddagrab counts them: the first adapter's outputs."""
    # IDXGIFactory1, whose EnumAdapters is method 7, as EnumOutputs and GetDesc are in theirs.
    guid = (ctypes.c_ubyte * 16).from_buffer_copy(bytes.fromhex("78ae0a776ff2ba4da829253c83d1b387"))
    factory, adapter, names = ctypes.c_void_p(), ctypes.c_void_p(), []
    if ctypes.WinDLL("dxgi").CreateDXGIFactory1(ctypes.byref(guid), ctypes.byref(factory)) != 0:
        return names
    try:
        out = ctypes.POINTER(ctypes.c_void_p)
        if _method(factory, 7, wintypes.UINT, out)(factory, 0, ctypes.byref(adapter)) != 0:
            return names
        try:
            while True:
                output, desc = ctypes.c_void_p(), OutputDesc()
                if _method(adapter, 7, wintypes.UINT, out)(adapter, len(names), ctypes.byref(output)) != 0:
                    return names
                _method(output, 7, ctypes.POINTER(OutputDesc))(output, ctypes.byref(desc))
                _release(output)
                names.append(desc.name)
        finally:
            _release(adapter)
    finally:
        _release(factory)


def output_index(name, wait=5.0):
    """ddagrab's number for that monitor; it takes a moment to show up after attaching."""
    until = time.monotonic() + wait
    while True:
        names = dxgi_outputs()
        if name in names:
            return names.index(name)
        if time.monotonic() > until:
            return None
        time.sleep(0.2)


if __name__ == "__main__":
    json.dump(displays(), sys.stdout, indent=1)
