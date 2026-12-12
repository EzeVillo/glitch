"""App icons as PNG, taken from their Start menu entry (shell:AppsFolder\\<AppID>).

The shell gives the same picture the Start menu shows, for packaged apps (their
logo) and for desktop ones (the .exe's icon) alike. Standard library only.
"""
import ctypes
import struct
import sys
import zlib
from ctypes import wintypes

WINDOWS = sys.platform == "win32"
SIZE = 128
SIIGBF_BIGGERSIZEOK = 0x01
SIIGBF_ICONONLY = 0x04
COINIT_APARTMENTTHREADED = 0x2
DIB_RGB_COLORS = 0


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    def __init__(self, text):
        super().__init__()
        parts = text.strip("{}").split("-")
        self.Data1 = int(parts[0], 16)
        self.Data2 = int(parts[1], 16)
        self.Data3 = int(parts[2], 16)
        rest = bytes.fromhex(parts[3] + parts[4])
        for i, byte in enumerate(rest):
            self.Data4[i] = byte


class SIZE_T(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class BITMAP(ctypes.Structure):
    _fields_ = [("bmType", ctypes.c_long), ("bmWidth", ctypes.c_long), ("bmHeight", ctypes.c_long),
                ("bmWidthBytes", ctypes.c_long), ("bmPlanes", wintypes.WORD),
                ("bmBitsPixel", wintypes.WORD), ("bmBits", ctypes.c_void_p)]


IID_IShellItemImageFactory = "{bcc18b79-ba16-442f-80c4-8a59c30c463b}"

if WINDOWS:
    ole32 = ctypes.WinDLL("ole32")
    shell32 = ctypes.WinDLL("shell32")
    gdi32 = ctypes.WinDLL("gdi32")
    user32 = ctypes.WinDLL("user32")
    shell32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
    gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]


def _method(pointer, index, restype, *argtypes):
    """A COM method from the object's vtable."""
    vtable = ctypes.cast(ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0],
                         ctypes.POINTER(ctypes.c_void_p))
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])


def png(width, height, rgba):
    """Encode straight RGBA rows as a PNG."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    stride = width * 4
    raw = b"".join(b"\x00" + rgba[row * stride:(row + 1) * stride] for row in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def to_rgba(bgra):
    """The shell's premultiplied BGRA pixels as straight RGBA. A bitmap without
    alpha (all zero) is opaque."""
    data = bytearray(bgra)
    opaque = not any(data[3::4])
    for i in range(0, len(data), 4):
        b, g, r, a = data[i], data[i + 1], data[i + 2], data[i + 3]
        if opaque:
            a = 255
        elif 0 < a < 255:
            r, g, b = (min(255, c * 255 // a) for c in (r, g, b))
        data[i], data[i + 1], data[i + 2], data[i + 3] = r, g, b, a
    return bytes(data)


def bitmap_png(hbitmap):
    info = BITMAP()
    gdi32.GetObjectW(hbitmap, ctypes.sizeof(info), ctypes.byref(info))
    width, height = info.bmWidth, info.bmHeight
    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(header)
    header.biWidth = width
    header.biHeight = -height  # top-down rows
    header.biPlanes = 1
    header.biBitCount = 32
    buffer = ctypes.create_string_buffer(width * height * 4)
    dc = user32.GetDC(None)
    try:
        if not gdi32.GetDIBits(dc, hbitmap, 0, height, buffer, ctypes.byref(header), DIB_RGB_COLORS):
            return b""
    finally:
        user32.ReleaseDC(None, dc)
    return png(width, height, to_rgba(buffer.raw))


def app_icon(aumid, size=SIZE):
    """The PNG of a Start menu entry's icon, or b""."""
    if not aumid:
        return b""
    return shell_icon("shell:AppsFolder\\" + aumid, size)


def shell_icon(name, size=SIZE):
    """The PNG of what the shell shows for a parsing name (a Start menu entry or a
    program's path), or b""."""
    if not WINDOWS or not name:
        return b""
    initialized = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED) >= 0
    try:
        factory = ctypes.c_void_p()
        iid = GUID(IID_IShellItemImageFactory)
        if shell32.SHCreateItemFromParsingName(name, None,
                                               ctypes.byref(iid), ctypes.byref(factory)) < 0:
            return b""
        try:
            hbitmap = wintypes.HBITMAP()
            get_image = _method(factory, 3, ctypes.c_long, SIZE_T, ctypes.c_int, ctypes.POINTER(wintypes.HBITMAP))
            if get_image(factory, SIZE_T(size, size), SIIGBF_ICONONLY | SIIGBF_BIGGERSIZEOK,
                         ctypes.byref(hbitmap)) < 0:
                return b""
            try:
                return bitmap_png(hbitmap)
            finally:
                gdi32.DeleteObject(hbitmap)
        finally:
            _method(factory, 2, ctypes.c_ulong)(factory)
    finally:
        if initialized:
            ole32.CoUninitialize()
