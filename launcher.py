"""The apps the tablet's "Abrir…" menu can open on the PC.

Only the apps listed here can be opened: the tablet sends an id, never a path or a
command. An app already open is brought forward; otherwise it is started from its
Start menu entry, found by name or id each time, so an update that renames it
("IntelliJ IDEA 2026.2.1" → "2026.2.2") keeps working.
"""
import hashlib
import json
import re
import subprocess
import threading
import time

import icons
import pc_actions

# id, label on the tablet, Start menu entry (a regex matched in full against the
# entry's name or its id), and the programs whose windows are the app.
APPS = [
    {"id": "claude", "label": "Claude", "start": r"(AnthropicPBC\.)?Claude_[^!]+!Claude", "exes": ("claude.exe",)},
    # The Codex desktop app is listed as "ChatGPT"; its package is OpenAI.Codex.
    {"id": "codex", "label": "Codex", "start": r"OpenAI\.Codex_[^!]+!App", "exes": ("chatgpt.exe",)},
    {"id": "cursor", "label": "Cursor", "start": r"Cursor|Anysphere\.Cursor", "exes": ("cursor.exe",)},
    {"id": "copilot", "label": "Copilot", "start": r"com\.github\.githubapp", "exes": ("github.exe",)},
    {"id": "vscode", "label": "VS Code", "start": r"Visual Studio Code", "exes": ("code.exe",)},
    {"id": "intellij", "label": "IntelliJ", "start": r"IntelliJ IDEA( Ultimate| Community Edition)?( [\d.]+)?",
     "exes": ("idea64.exe",)},
    {"id": "docker", "label": "Docker", "start": r"Docker Desktop", "exes": ("docker desktop.exe",)},
    {"id": "postman", "label": "Postman", "start": r"Postman", "exes": ("postman.exe",)},
    {"id": "villotty", "label": "Villotty", "start": r"com\.villotty\.app", "exes": ("villotty.exe",)},
    {"id": "dbeaver", "label": "DBeaver", "start": r"DBeaver", "exes": ("dbeaver.exe",)},
]
BY_ID = {app["id"]: app for app in APPS}

# The Start menu changes only when something is installed or updated.
START_TTL = 600
_START = {"at": 0.0, "entries": []}
_START_LOCK = threading.Lock()
CREATE_NO_WINDOW = 0x08000000
# id -> (version, PNG). The tablet downloads an icon again only when its version changes.
ICONS = {}
ICON_REFRESH = 3600
ICON_RETRY = 15


def listing():
    """What the tablet shows: id, label and icon version, in menu order."""
    return [{"id": app["id"], "label": app["label"], "icon": ICONS.get(app["id"], ("",))[0]}
            for app in APPS]


def icon(app_id):
    """The app's icon as PNG, or None."""
    found = ICONS.get(app_id)
    return found[1] if found else None


def refresh_icons():
    entries = start_entries(refresh=True)
    for app in APPS:
        try:
            data = icons.app_icon(pick_entry(entries, app["start"]))
        except Exception:
            data = b""
        if data:
            ICONS[app["id"]] = (hashlib.sha1(data).hexdigest()[:10], data)


def start_entries(refresh=False):
    """The Start menu's apps: [(name, id)]. Cached; Get-StartApps takes a second."""
    with _START_LOCK:
        if refresh or not _START["entries"] or time.time() - _START["at"] > START_TTL:
            try:
                out = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                     "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                    capture_output=True, timeout=20, creationflags=CREATE_NO_WINDOW,
                ).stdout.decode("utf-8", "replace")
                found = json.loads(out) if out.strip() else []
                if isinstance(found, dict):
                    found = [found]
                _START["entries"] = [(item.get("Name") or "", item.get("AppID") or "") for item in found]
                _START["at"] = time.time()
            except Exception:
                pass
        return list(_START["entries"])


def version_key(name):
    return tuple(int(part) for part in re.findall(r"\d+", name))


def pick_entry(entries, pattern):
    """The Start menu id for an app: among the entries that match, the newest version."""
    rule = re.compile(pattern, re.IGNORECASE)
    matches = [(name, aumid) for name, aumid in entries
               if rule.fullmatch(name) or rule.fullmatch(aumid)]
    if not matches:
        return ""
    matches.sort(key=lambda entry: version_key(entry[0]))
    return matches[-1][1]


def app_windows(windows, table, exes):
    """The app's visible windows, frontmost first."""
    return [hwnd for hwnd, pid, _ in windows if table.get(pid, (0, ""))[1].lower() in exes]


def open_app(app_id):
    """Bring the app forward, or start it. Returns an error message or None."""
    app = BY_ID.get(app_id)
    if app is None:
        return "unknown app"
    if not pc_actions.WINDOWS:
        return "not windows"
    shown = app_windows(pc_actions.top_windows(), pc_actions.processes(), app["exes"])
    if shown and pc_actions.focus(shown[0]):
        return None
    aumid = pick_entry(start_entries(), app["start"]) or pick_entry(start_entries(refresh=True), app["start"])
    if not aumid:
        return "not installed"
    # Opening it from the Start menu also makes a single-instance app in the tray show
    # its window, the same as clicking it there.
    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + aumid])
    threading.Thread(target=focus_when_shown, args=(app["exes"],), daemon=True).start()
    return None


def focus_when_shown(exes, wait=60.0):
    """A starting app may open behind the window in front: bring it forward once it shows
    (IntelliJ takes about 20 s)."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(0.5)
        shown = app_windows(pc_actions.top_windows(), pc_actions.processes(), exes)
        if shown:
            pc_actions.focus(shown[0])
            return


def icon_waits():
    """Seconds to wait after each reading. Right after Windows starts, the Start menu may
    not answer yet: while an icon is missing it is read again soon, then less and less
    often, since the app may simply not be installed."""
    retry = ICON_RETRY
    while True:
        if all(app["id"] in ICONS for app in APPS):
            yield ICON_REFRESH
        else:
            yield retry
            retry = min(retry * 2, ICON_REFRESH)


def warm():
    """Read the Start menu and the icons at startup, so the first tap is quick, and
    again every hour, so an update's new icon reaches the tablet."""
    def loop():
        waits = icon_waits()
        while True:
            refresh_icons()
            time.sleep(next(waits))

    threading.Thread(target=loop, name="start-menu", daemon=True).start()
