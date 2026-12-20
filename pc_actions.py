"""Windows actions the tablet can ask for: bring a chat's window forward, lock the PC.

Also tells the agent hooks which windows belong to them (their ancestor processes and
console), so "Ir al chat" can find the window of the session that is waiting.
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

WINDOWS = sys.platform == "win32"
TH32CS_SNAPPROCESS = 0x00000002
GA_ROOTOWNER = 3
SW_RESTORE = 9
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x0002
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
DWMWA_CLOAKED = 14


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


if WINDOWS:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetConsoleWindow.restype = wintypes.HWND
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
    kernel32.GetTickCount.restype = wintypes.DWORD
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetApplicationUserModelId.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint32), wintypes.LPWSTR]
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    shell32 = ctypes.WinDLL("shell32")
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
# Helper windows every app has; never the chat.
HELPER_TITLES = {"Default IME", "MSCTFIME UI", "DDE Server Window", ""}


def processes():
    """pid -> (parent pid, exe name)."""
    if not WINDOWS:
        return {}
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return {}
    table = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


SHELL_ROOTS = {"explorer.exe", "svchost.exe", "services.exe", "wininit.exe", "winlogon.exe"}


def ancestors(pid=None, limit=16):
    """The chain of parent process ids of a hook, nearest first, up to the app the
    user started (the desktop shell's windows are never the chat)."""
    table = processes()
    chain = []
    current = table.get(pid or os.getpid(), (0, ""))[0]
    while current and current not in chain and len(chain) < limit:
        if table.get(current, (0, ""))[1].lower() in SHELL_ROOTS:
            break
        chain.append(current)
        current = table.get(current, (0, ""))[0]
    return chain


def console_window():
    """The window that shows this process's console, through the pseudo console's owner."""
    if not WINDOWS:
        return 0
    hwnd = kernel32.GetConsoleWindow()
    if not hwnd:
        return 0
    root = user32.GetAncestor(hwnd, GA_ROOTOWNER) or hwnd
    return int(root) if user32.IsWindowVisible(root) else 0


def hook_origin(agent_exes=()):
    """What a hook process sends so the server can find its chat's window later.

    agent_exes: exe names of the agent itself; the nearest such ancestor is sent as
    "agent", so the server can tell when that process is gone.
    """
    try:
        table = processes()
        pids = ancestors()
        origin = {"pids": pids, "console": console_window(), "agents": agent_pids(pids, table)}
        for pid in pids:
            if table.get(pid, (0, ""))[1].lower() in agent_exes:
                origin["agent"] = pid
                break
        return origin
    except Exception:
        return {}


# Codex's own process, in the desktop app and run in a terminal alike.
CODEX_EXES = ("codex.exe",)


# What each agent puts in its commands' environment to name the session running them.
# A run launched from that session's shell inherits it, however its processes chain.
LAUNCHER_VARS = (
    ("CLAUDE_CODE_SESSION_ID", "claude"),
    ("CODEX_THREAD_ID", "codex"),
    ("GROK_SESSION_ID", "cursor-cli"),
    ("COPILOT_AGENT_SESSION_ID", "copilot"),
)


def launcher_hints(env=None):
    """The sessions (as "source:id") whose shell this process descends from."""
    env = os.environ if env is None else env
    return [f"{source}:{env[name]}" for name, source in LAUNCHER_VARS if env.get(name)]


def run_kind(env=None, chain=None):
    """How the agent running this hook is run: "remote" for a session of
    `claude remote-control`, which someone follows from claude.ai or the app;
    "headless" for a one-shot command-line run, the way another agent orchestrates
    it; "" for an ordinary chat.

    chain: the arguments of the agent ancestors, nearest first (read when None)."""
    env = os.environ if env is None else env
    if chain is None:
        try:
            chain = agent_chain(ancestors(), processes())
        except Exception:
            chain = []
    # Remote Control runs each session with --print, and maybe as the SDK: it is
    # still a chat someone follows, so this check goes first.
    if is_remote_control(chain):
        return "remote"
    if str(env.get("CLAUDE_CODE_ENTRYPOINT") or "").startswith("sdk-"):
        return "headless"
    return "headless" if chain and is_headless(chain[0]) else ""


def headless_run(env=None, chain=None):
    """Whether the agent running this hook is a one-shot command-line run, the way
    another agent orchestrates it, instead of a chat someone follows."""
    return run_kind(env, chain) == "headless"


def is_remote_control(chain):
    """True for a session that `claude remote-control` serves: the agent talks to
    claude.ai (--sdk-url), or the agent that launched it is `claude remote-control`."""
    if not chain:
        return False
    if any(arg.lower().startswith("--sdk-url") for arg in chain[0][1:]):
        return True
    return len(chain) > 1 and "remote-control" in [arg.lower() for arg in chain[1][1:3]]

ProcessCommandLineInformation = 60
# The agents' own processes; under node, the script names them.
AGENT_EXES = {"claude.exe", "codex.exe", "copilot.exe", "agent.exe", "cursor-agent.exe"}
AGENT_SCRIPTS = ("codex", "copilot", "cursor-agent", "claude-code")
# Flags of a one-shot run without a chat: `claude -p`, `agent -p`, `copilot -p`...
PRINT_FLAGS = {"-p", "--print", "--prompt", "--single", "--prompt-file"}
# Editors whose chats run inside the app's own process (one for all of them).
AGENT_APP_EXES = {"cursor.exe", "code.exe"}


def command_line(pid):
    """A process's arguments, or [] when it cannot be read."""
    if not WINDOWS:
        return []
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return []
    try:
        size = wintypes.ULONG(0)
        ntdll.NtQueryInformationProcess(handle, ProcessCommandLineInformation, None, 0, ctypes.byref(size))
        if not size.value:
            return []
        buffer = ctypes.create_string_buffer(size.value)
        if ntdll.NtQueryInformationProcess(
                handle, ProcessCommandLineInformation, buffer, size, ctypes.byref(size)):
            return []
        # UNICODE_STRING: length in bytes, then (after padding) the text's address.
        length = ctypes.c_ushort.from_buffer(buffer, 0).value
        text = ctypes.wstring_at(ctypes.c_void_p.from_buffer(buffer, ctypes.sizeof(ctypes.c_void_p)).value,
                                 length // 2)
    finally:
        kernel32.CloseHandle(handle)
    count = ctypes.c_int(0)
    argv = shell32.CommandLineToArgvW(text, ctypes.byref(count))
    if not argv:
        return []
    try:
        return [argv[i] for i in range(count.value)]
    finally:
        kernel32.LocalFree(argv)


def is_headless(args):
    """True for an agent run once from a command line (likely by another agent)."""
    rest = [arg.lower() for arg in args[1:]]
    if PRINT_FLAGS & set(rest):
        return True
    # `codex exec` (alias `e`); under node, codex's script comes first.
    if "codex" not in " ".join(args[:2]).lower():
        return False
    words = [arg for arg in rest if not arg.startswith("-") and "codex" not in arg]
    return "exec" in words or words[:1] == ["e"]


def agent_pids(pids, table, reader=None):
    """The ancestors that are agents themselves, nearest first (a hook's own agent,
    then the agent that launched it, if any)."""
    reader = reader or command_line
    found = []
    for pid in pids:
        exe = table.get(pid, (0, ""))[1].lower()
        if exe in AGENT_EXES or exe in AGENT_APP_EXES:
            found.append(pid)
        elif exe == "node.exe":
            if any(name in " ".join(reader(pid)[1:3]).lower() for name in AGENT_SCRIPTS):
                found.append(pid)
    return found


def agent_args(pids, table, reader=command_line):
    """The arguments of the nearest ancestor that is the agent itself, or []."""
    for pid in agent_pids(pids, table, reader):
        return reader(pid)
    return []


def agent_chain(pids, table, reader=command_line):
    """The arguments of the agent itself and of the agent that launched it, if any."""
    return [reader(pid) for pid in agent_pids(pids, table, reader)[:2]]


def window_title(hwnd):
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def top_windows():
    """Visible, titled top-level windows in Z order: (hwnd, pid, title)."""
    found = []
    dwmapi = ctypes.WinDLL("dwmapi")

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        cloaked = wintypes.DWORD()
        dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        title = window_title(hwnd)
        if cloaked.value or not title:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.append((int(hwnd), pid.value, title))
        return True

    user32.EnumWindows(collect, 0)
    return found


def pick_window(windows, pids, console, hints):
    """The chat's window: its console, else the nearest ancestor with a window.

    Among several windows of one process (Cursor opens one per folder), the one whose
    title names the session or project wins; otherwise the frontmost.
    """
    if console and any(hwnd == console for hwnd, _, _ in windows):
        return console
    hints = [hint.casefold() for hint in hints if hint]
    for pid in pids:
        mine = [(hwnd, title) for hwnd, owner, title in windows if owner == pid]
        if not mine:
            continue
        for hint in hints:
            for hwnd, title in mine:
                if hint in title.casefold():
                    return hwnd
        return mine[0][0]
    return 0


def focus(hwnd):
    """Bring a window forward from a background process. True when it is in front."""
    if not WINDOWS or not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    # Windows lets a process take the foreground right after a key press of its own.
    user32.keybd_event(VK_MENU, 0, 0, 0)
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    if user32.GetForegroundWindow() != hwnd:
        user32.SwitchToThisWindow(hwnd, True)
        time.sleep(0.05)
    return user32.GetForegroundWindow() == hwnd


# When a chat has not said where it lives yet: the apps each agent usually runs in.
# The CLIs run in a terminal: Villotty first, then Windows Terminal.
AGENT_APPS = {
    "cursor": ("cursor.exe",),
    # Cursor's CLI runs in a terminal, or under the agent that delegated to it.
    "cursor-cli": ("villotty.exe", "windowsterminal.exe", "code.exe", "cursor.exe", "claude.exe"),
    "claude": ("claude.exe", "villotty.exe", "windowsterminal.exe", "code.exe", "cursor.exe"),
    # The Codex desktop app is ChatGPT.exe (package OpenAI.Codex); codex.exe is its engine.
    "codex": ("chatgpt.exe", "codex.exe", "villotty.exe", "windowsterminal.exe", "code.exe"),
    # The GitHub Copilot desktop app is github.exe; the CLI runs in a terminal.
    "copilot": ("github.exe", "villotty.exe", "windowsterminal.exe", "code.exe"),
}


def pick_by_app(windows, table, source, hints):
    apps = AGENT_APPS.get(source, ())
    mine = [(hwnd, title, apps.index(table.get(pid, (0, ""))[1].lower()))
            for hwnd, pid, title in windows if table.get(pid, (0, ""))[1].lower() in apps]
    hints = [hint.casefold() for hint in hints if hint]
    for hint in hints:
        for hwnd, title, _ in mine:
            if hint in title.casefold():
                return hwnd
    mine.sort(key=lambda found: found[2])
    return mine[0][0] if mine else 0


def hidden_windows():
    """Hidden top-level windows with a real title: pid -> hwnd (an app closed to the tray)."""
    found = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(hwnd, _):
        if user32.IsWindowVisible(hwnd) or user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        if window_title(hwnd) in HELPER_TITLES:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.setdefault(pid.value, int(hwnd))
        return True

    user32.EnumWindows(collect, 0)
    return found


# Start menu ids of agent apps that are not packaged (no id in the process).
START_IDS = {"github.exe": "com.github.githubapp"}


def app_id(pid):
    """The Start menu id of a packaged app's process (OpenAI.Codex_…!App), or ""."""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        length = ctypes.c_uint32(512)
        buffer = ctypes.create_unicode_buffer(512)
        if kernel32.GetApplicationUserModelId(handle, ctypes.byref(length), buffer) != 0:
            return ""
        return buffer.value
    finally:
        kernel32.CloseHandle(handle)


def wake_from_tray(pid, hwnd):
    """Show an app that lives in the tray. Opening it again from the Start menu makes a
    single-instance app show its window, the same as clicking it; an app without a
    Start menu id gets its window shown directly."""
    aumid = app_id(pid) or START_IDS.get(processes().get(pid, (0, ""))[1].lower(), "")
    if aumid:
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + aumid])
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            time.sleep(0.25)
            shown = [found for found, owner, _ in top_windows() if owner == pid]
            if shown:
                return focus(shown[0])
        return False
    user32.ShowWindow(hwnd, SW_RESTORE)
    return focus(hwnd)


def focus_session(origin, hints, source=""):
    if not WINDOWS:
        return False
    windows = top_windows()
    origin = origin or {}
    pids = origin.get("pids") or []
    hwnd = pick_window(windows, pids, origin.get("console") or 0, hints)
    table = None
    if not hwnd and source:
        table = processes()
        hwnd = pick_by_app(windows, table, source, hints)
    if hwnd:
        return focus(hwnd)
    # No visible window: the chat's app may be closed to the tray.
    hidden = hidden_windows()
    candidates = list(pids)
    if source:
        table = table or processes()
        apps = AGENT_APPS.get(source, ())
        for app in apps:
            candidates += [pid for pid, (_, exe) in table.items() if exe.lower() == app]
    for pid in candidates:
        if pid in hidden:
            return wake_from_tray(pid, hidden[pid])
    return False


def lock():
    return bool(WINDOWS and user32.LockWorkStation())


def idle_seconds():
    """Seconds since the last keyboard or mouse input on this PC."""
    if not WINDOWS:
        return 0.0
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0
