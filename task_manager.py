"""The tablet's "Cerrar…" menu: the PC's apps by memory, and closing them.

An app is what the Task Manager lists under "Apps": a program with a visible window,
with the processes it started counted in (Chrome's renderers, a terminal's shells).
The tablet only ever sends back an id this module gave it (pid and start time), so a
pid reused by another program is never closed by mistake.

Closing ends the app's processes at once, like the Task Manager's "End task": the
app is not asked, so unsaved work is lost.
"""
import ctypes
import hashlib
import os
import threading
import time
from ctypes import wintypes

import icons
import launcher
import pc_actions

WINDOWS = pc_actions.WINDOWS
LIMIT = 8
# The desktop itself and Windows' own windows: closing them breaks the session.
HIDDEN_EXES = {
    "explorer.exe", "dwm.exe", "applicationframehost.exe", "shellexperiencehost.exe",
    "startmenuexperiencehost.exe", "searchhost.exe", "searchapp.exe", "textinputhost.exe",
    "lockapp.exe", "taskmgr.exe", "sihost.exe", "ctfmon.exe", "csrss.exe", "winlogon.exe",
    "widgets.exe", "systemsettings.exe", "securityhealthsystray.exe",
}
# Windows' helpers that run in the user's session without a window.
SYSTEM_HELPERS = {
    "svchost.exe", "runtimebroker.exe", "dllhost.exe", "conhost.exe", "taskhostw.exe",
    "fontdrvhost.exe", "backgroundtaskhost.exe", "smartscreen.exe", "searchindexer.exe",
    "securityhealthservice.exe", "useroobebroker.exe", "audiodg.exe", "wmiprvse.exe",
}
# A program without a window is listed only when it uses this much: Chrome left
# running after its last window, an app closed to the tray.
BACKGROUND_MIN = 100 * 1024 * 1024
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class PROCESS_MEMORY_COUNTERS_EX2(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
        ("PrivateWorkingSetSize", ctypes.c_size_t),
        ("SharedCommitUsage", ctypes.c_uint64),
    ]


if WINDOWS:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    version = ctypes.WinDLL("version")
    _OpenProcess = kernel32.OpenProcess
    _OpenProcess.restype = wintypes.HANDLE
    _OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _CloseHandle = kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    version.VerQueryValueW.argtypes = [
        ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]

_LOCK = threading.Lock()
# pid -> (start time, cpu time in 100 ns, when it was read): the last reading, for CPU %.
_LAST = {"at": 0.0, "cpu": {}}
# program path -> name, icon version; icon version -> PNG.
_LABELS = {}
_PATH_ICONS = {}
ICONS = {}


def _filetime(value):
    return (value.dwHighDateTime << 32) | value.dwLowDateTime


def read_process(pid):
    """(start time, cpu time in 100 ns, private memory in bytes, path), or None."""
    handle = _OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                        ctypes.byref(kernel), ctypes.byref(user)):
            return None
        counters = PROCESS_MEMORY_COUNTERS_EX2()
        counters.cb = ctypes.sizeof(counters)
        memory = 0
        if kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            # What the Task Manager's "Memory" column shows; older Windows lack it.
            memory = counters.PrivateWorkingSetSize or counters.WorkingSetSize
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(1024)
        path = buffer.value if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) else ""
        return _filetime(created), _filetime(kernel) + _filetime(user), memory, path
    finally:
        _CloseHandle(handle)


def children_of(table):
    found = {}
    for pid, (parent, _) in table.items():
        if parent != pid:
            found.setdefault(parent, []).append(pid)
    return found


def app_root(pid, table):
    """The first process of the program that owns a window: Chrome's renderers and
    windows all belong to its first chrome.exe."""
    exe = table.get(pid, (0, ""))[1].lower()
    root, seen = pid, {pid}
    while True:
        parent = table.get(root, (0, ""))[0]
        if parent in seen or table.get(parent, (0, ""))[1].lower() != exe:
            return root
        seen.add(parent)
        root = parent


def tree(root, children, others):
    """The root and everything it started, except what belongs to other apps."""
    pids, pending = [], [root]
    while pending:
        pid = pending.pop()
        if pid in pids:
            continue
        pids.append(pid)
        pending += [child for child in children.get(pid, ()) if child not in others]
    return pids


def group_apps(windows, table, protected, background=()):
    """{root pid: {"exe", "pids", "hwnds"}} for the programs with a window, then the
    programs without one among the background pids (hwnds empty). Programs that are or
    started this server, and Windows' own, are left out."""
    groups = {}
    for hwnd, pid, _ in windows:
        exe = table.get(pid, (0, ""))[1]
        if not exe or exe.lower() in HIDDEN_EXES:
            continue
        root = app_root(pid, table)
        groups.setdefault(root, {"exe": exe, "hwnds": []})["hwnds"].append(hwnd)
    children = children_of(table)
    roots = set(groups)
    claimed = set()
    for root, group in list(groups.items()):
        group["pids"] = tree(root, children, roots - {root})
        claimed.update(group["pids"])
        if protected.intersection(group["pids"]):
            del groups[root]
    # What is left: the first process of each program without a window.
    hidden = {}
    for pid in background:
        exe = table.get(pid, (0, ""))[1]
        if pid in claimed or not exe or exe.lower() in HIDDEN_EXES | SYSTEM_HELPERS:
            continue
        root = app_root(pid, table)
        if root not in claimed and root in background:
            hidden.setdefault(root, {"exe": table[root][1], "hwnds": []})
    others = roots | set(hidden)
    for root, group in hidden.items():
        group["pids"] = [pid for pid in tree(root, children, others - {root}) if pid not in claimed]
        if not protected.intersection(group["pids"]):
            groups[root] = group
    return groups


def user_pids(table):
    """The processes in this user's session: services (session 0) are not apps."""
    mine = wintypes.DWORD()
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(mine)):
        return set()
    found = set()
    session = wintypes.DWORD()
    for pid in table:
        if kernel32.ProcessIdToSessionId(pid, ctypes.byref(session)) and session.value == mine.value:
            found.add(pid)
    return found


def cpu_percent(before, after, seconds, cpus):
    """The share of the whole PC a set of processes used between two readings."""
    if seconds <= 0:
        return 0.0
    used = sum(max(0, after[pid][1] - before[pid][1]) for pid in after
               if pid in before and before[pid][0] == after[pid][0])
    return min(100.0, used / (seconds * 1e7 * max(1, cpus)) * 100.0)


def label_for(exe, path):
    """The name to show: the launcher's, else the program's description, else its file."""
    lowered = exe.lower()
    for app in launcher.APPS:
        if lowered in app["exes"]:
            return app["label"]
    if path not in _LABELS:
        _LABELS[path] = description(path)
    name = _LABELS[path]
    if "." in name and " " not in name:
        # A package's id ("WhatsApp.Root"): its first part is the name.
        name = name.split(".", 1)[0]
    if not name or len(name) > 28:
        name = exe[:-4] if lowered.endswith(".exe") else exe
        name = name.split(".", 1)[0]
        name = name[:1].upper() + name[1:]
    return name


def description(path):
    """The FileDescription in a program's version resource, or ""."""
    if not WINDOWS or not path:
        return ""
    try:
        size = version.GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        data = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(path, 0, size, data):
            return ""
        pointer, length = ctypes.c_void_p(), wintypes.UINT()
        if not version.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(pointer),
                                      ctypes.byref(length)) or length.value < 4:
            return ""
        lang, codepage = ctypes.cast(pointer, ctypes.POINTER(wintypes.WORD * 2)).contents
        for field in ("FileDescription", "ProductName"):
            key = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\{field}"
            if version.VerQueryValueW(data, key, ctypes.byref(pointer), ctypes.byref(length)) and length.value:
                text = ctypes.wstring_at(pointer, length.value).rstrip("\x00").strip()
                if text:
                    return text
    except Exception:
        pass
    return ""


def icon_for(pid, path):
    """The icon's version for an app, reading it the first time; "" without one."""
    if path in _PATH_ICONS:
        return _PATH_ICONS[path]
    data = b""
    try:
        aumid = pc_actions.app_id(pid)
        data = icons.app_icon(aumid) if aumid else b""
        data = data or icons.shell_icon(path)
    except Exception:
        data = b""
    found = hashlib.sha1(data).hexdigest()[:12] if data else ""
    if data:
        ICONS[found] = data
    _PATH_ICONS[path] = found
    return found


def icon(version_id):
    return ICONS.get(version_id)


def protected_pids():
    """This server and what started it: closing them would take the tablet down."""
    try:
        return {os.getpid(), *pc_actions.ancestors()}
    except Exception:
        return {os.getpid()}


def app_id_of(root, created):
    return f"{root}-{created}"


def parse_id(value):
    try:
        root, created = str(value).split("-", 1)
        return int(root), int(created)
    except (TypeError, ValueError):
        return None


def listing():
    """The apps that use the most memory, with CPU %."""
    if not WINDOWS:
        return []
    with _LOCK:
        table = pc_actions.processes()
        groups = group_apps(pc_actions.top_windows(), table, protected_pids(), user_pids(table))
        pids = [pid for group in groups.values() for pid in group["pids"]]
        before, before_at = _LAST["cpu"], _LAST["at"]
        if time.monotonic() - before_at > 5 or not before:
            # Nothing recent to compare with: a short second reading.
            before = {pid: read_process(pid) for pid in pids}
            before = {pid: found for pid, found in before.items() if found}
            before_at = time.monotonic()
            time.sleep(0.3)
        readings = {pid: read_process(pid) for pid in pids}
        readings = {pid: found for pid, found in readings.items() if found}
        at = time.monotonic()
        _LAST["cpu"], _LAST["at"] = readings, at
        cpus = os.cpu_count() or 1
        apps = []
        for root, group in groups.items():
            first = readings.get(root)
            if first is None:
                continue
            mine = {pid: readings[pid] for pid in group["pids"] if pid in readings}
            memory = sum(found[2] for found in mine.values())
            if not group["hwnds"] and memory < BACKGROUND_MIN:
                continue
            apps.append({
                "id": app_id_of(root, first[0]),
                "label": label_for(group["exe"], first[3]),
                "icon": icon_for(root, first[3]),
                "memory": memory,
                "cpu": round(cpu_percent(before, mine, at - before_at, cpus), 1),
                "background": not group["hwnds"],
            })
        apps.sort(key=lambda item: item["memory"], reverse=True)
        return apps[:LIMIT]


def close(app_id):
    """End an app's processes, the app first. Returns an error message or None."""
    if not WINDOWS:
        return "not windows"
    parsed = parse_id(app_id)
    if parsed is None:
        return "unknown app"
    root, created = parsed
    with _LOCK:
        table = pc_actions.processes()
        group = group_apps(pc_actions.top_windows(), table, protected_pids(), user_pids(table)).get(root)
        first = read_process(root) if group else None
        if group is None or first is None or first[0] != created:
            return "gone"
        failed = terminate([root] + [pid for pid in group["pids"] if pid != root])
        return "denied" if root in failed else None


def terminate(pids):
    """End the processes; returns the ones that could not be ended."""
    failed = []
    for pid in pids:
        handle = _OpenProcess(PROCESS_TERMINATE, False, pid)
        if not handle:
            failed.append(pid)
            continue
        try:
            if not kernel32.TerminateProcess(handle, 1):
                failed.append(pid)
        finally:
            _CloseHandle(handle)
    return failed
