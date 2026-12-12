"""Find Claude Code turns the user interrupted.

An interrupted turn sends no Stop hook, so Glitch would keep it working. The session's
transcript records the interruption as a user message "[Request interrupted by user…]".
"""
import json
import os
from datetime import datetime
from pathlib import Path

MARKER = "[Request interrupted by user"
# Enough of the end of a transcript to reach its last message past bulky records.
TAIL = 1024 * 1024


def claude_home(env=None):
    env = os.environ if env is None else env
    return Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def message_text(message):
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(block.get("text", "") for block in content
                        if isinstance(block, dict) and block.get("type") == "text")
    return ""


def interrupted_at(lines):
    """When the main thread's last message is an interruption, its time; else None."""
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("type") not in ("user", "assistant"):
            continue
        if record.get("isSidechain"):
            continue
        if record["type"] == "assistant" or not message_text(record.get("message")).startswith(MARKER):
            return None
        try:
            return datetime.fromisoformat(str(record.get("timestamp")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


class ClaudeInterrupts:
    """Reads each session's transcript again only when it changed."""

    def __init__(self, root=None):
        self.root = Path(root) if root else claude_home() / "projects"
        self.paths = {}
        self.seen = {}

    def transcript(self, session):
        path = self.paths.get(session)
        if path is None or not path.exists():
            path = next(self.root.glob(f"*/{session}.jsonl"), None)
            if path is None:
                return None
            self.paths[session] = path
        return path

    def interrupted(self, sessions):
        """session -> when its turn was interrupted, for those whose last message says so."""
        found = {}
        for session in sessions:
            path = self.transcript(session)
            if path is None:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            key = (stat.st_mtime_ns, stat.st_size)
            cached = self.seen.get(session)
            if cached and cached[0] == key:
                at = cached[1]
            else:
                with open(path, "rb") as handle:
                    handle.seek(max(0, stat.st_size - TAIL))
                    lines = handle.read().decode("utf-8", "replace").splitlines()
                at = interrupted_at(lines)
                self.seen[session] = (key, at)
            if at is not None:
                found[session] = at
        return found
