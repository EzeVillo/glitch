"""Read the display names exposed by the installed agents' local session stores."""
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

AGENT_NAMES = {
    "cursor": "Cursor",
    "cursor-cli": "Cursor CLI",
    "claude": "Claude Code",
    "codex": "Codex",
    "copilot": "Copilot",
}
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
UNTITLED = {"new chat", "new session", "untitled", "null", "~"}


def short_title(value):
    if not isinstance(value, str):
        return ""
    title = " ".join(value.split())
    if title.casefold() in UNTITLED:
        return ""
    return title if len(title) <= 88 else title[:87].rstrip() + "…"


def json_records(path, marker):
    with path.open("rb") as stream:
        for line in stream:
            if marker not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                yield record


def claude_title(root, session):
    for path in (root / "projects").glob(f"*/{session}.jsonl"):
        ai_title = custom_title = ""
        for row in json_records(path, b"Title\""):
            if row.get("type") == "custom-title":
                custom_title = short_title(row.get("customTitle"))
            elif row.get("type") == "ai-title":
                ai_title = short_title(row.get("aiTitle"))
        if custom_title or ai_title:
            return custom_title or ai_title
    return ""


def codex_title(root, session):
    title = ""
    for row in json_records(root / "session_index.jsonl", session.encode("ascii")):
        if row.get("id") == session:
            title = short_title(row.get("thread_name")) or title
    return title


def cursor_title(root, session):
    path = root / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
        queries = (
            ("SELECT value FROM composerHeaders WHERE composerId = ?", session),
            ("SELECT value FROM cursorDiskKV WHERE key = ?", f"composerData:{session}"),
        )
        for query, key in queries:
            try:
                row = db.execute(query, (key,)).fetchone()
                data = json.loads(row[0]) if row else None
            except (sqlite3.Error, ValueError, TypeError):
                continue
            if isinstance(data, dict) and (title := short_title(data.get("name"))):
                return title
    return ""


def copilot_title(root, session):
    path = root / "session-state" / session / "workspace.yaml"
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.startswith("name:"):
                continue
            # The workspace writer stores the name as a YAML scalar.
            value = line.removeprefix("name:").strip()
            if value.startswith("'") and value.endswith("'"):
                value = value[1:-1].replace("''", "'")
            elif value.startswith('"'):
                return short_title(json.loads(value))
            elif value.startswith(("'", "|", ">")):
                return ""
            return short_title(value)
    return ""


def native_title(source, session):
    if not UUID.fullmatch(session):
        return ""
    home = Path.home()
    try:
        if source == "claude":
            return claude_title(Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude"), session)
        if source == "codex":
            return codex_title(Path(os.environ.get("CODEX_HOME") or home / ".codex"), session)
        if source == "cursor" and os.environ.get("APPDATA"):
            return cursor_title(Path(os.environ["APPDATA"]), session)
        if source == "copilot":
            return copilot_title(home / ".copilot", session)
    except (OSError, ValueError, sqlite3.Error):
        pass  # A missing, locked or partially written store must never hide a completion.
    return ""
