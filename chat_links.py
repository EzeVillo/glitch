"""Links that open one chat inside its desktop app.

Bringing the window forward is not enough when one app holds many chats (Claude,
Codex, Cursor's Agents window, GitHub Copilot): these links make the app show the
chat itself. Verified on this PC on 2026-12-07:

- Claude desktop: claude://code/continue?session=local_<id>. The hooks send the CLI
  session id; the app's own record of the session (claude-code-sessions/…/local_*.json)
  maps it to its local_ id.
- Codex desktop (ChatGPT.exe): codex://threads/<thread id>, the id the hooks send.
- Cursor: cursor://anysphere.cursor-deeplink/agent?id=<composer id>, opened in the
  Agents window.
- GitHub Copilot desktop: github-app://sessions/<session id>. For a chat whose folder
  the app has not set up it asks first, at the PC.

A chat that runs in a terminal has no link: its console window is the chat.
"""
import json
import os
import re
import threading
import time
from pathlib import Path

UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
CLAUDE_LOCAL = re.compile(r"local_[A-Za-z0-9-]{1,64}")
# Claude's records are read again on a miss, but not more often than this.
CLAUDE_RESCAN = 10.0
_CLAUDE = {"at": 0.0, "ids": {}}
_CLAUDE_LOCK = threading.Lock()


def claude_roots():
    """Where Claude desktop keeps its Code sessions: a Store install moves its data out
    of %APPDATA%\\Claude into %LOCALAPPDATA%\\Claude-Data\\<package>."""
    roots = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots += sorted(Path(local, "Claude-Data").glob("*/claude-code-sessions"))
    appdata = os.environ.get("APPDATA")
    if appdata:
        roots.append(Path(appdata, "Claude", "claude-code-sessions"))
    return [root for root in roots if root.is_dir()]


def scan_claude():
    """CLI session id -> the desktop app's local_ id."""
    ids = {}
    for root in claude_roots():
        for path in root.glob("*/*/local_*.json"):
            try:
                with path.open(encoding="utf-8") as record:
                    data = json.load(record)
            except (OSError, ValueError):
                continue
            cli = data.get("cliSessionId") if isinstance(data, dict) else None
            local = data.get("sessionId") if isinstance(data, dict) else None
            if isinstance(cli, str) and isinstance(local, str) and CLAUDE_LOCAL.fullmatch(local):
                ids[cli.lower()] = local
    return ids


def claude_local_id(session):
    key = session.lower()
    with _CLAUDE_LOCK:
        found = _CLAUDE["ids"].get(key)
        if found is None and time.monotonic() - _CLAUDE["at"] > CLAUDE_RESCAN:
            _CLAUDE["ids"] = scan_claude()
            _CLAUDE["at"] = time.monotonic()
            found = _CLAUDE["ids"].get(key)
        return found


def link(source, session, origin=None):
    """The URL that opens this chat in its desktop app, or ""."""
    if (origin or {}).get("console") or not UUID.fullmatch(session or ""):
        return ""
    if source == "claude":
        local = claude_local_id(session)
        return f"claude://code/continue?session={local}" if local else ""
    if source == "codex":
        return f"codex://threads/{session}"
    if source == "cursor":
        return f"cursor://anysphere.cursor-deeplink/agent?id={session}"
    if source == "copilot":
        return f"github-app://sessions/{session}"
    return ""


def open_link(url):
    """Hand the link to the app that owns its scheme. True when Windows took it."""
    if not url or not hasattr(os, "startfile"):
        return False
    try:
        os.startfile(url)
    except OSError:
        return False
    return True
