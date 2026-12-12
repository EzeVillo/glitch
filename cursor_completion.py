"""Read explicit turn completions from Cursor's local logs.

Cursor does not always send a stop hook, so its own logs say when a turn ended.
The editor writes them in the Agent Host log; the Cursor app (molten) writes
agent.turn.start and agent.turn.outcome records in molten.log.
"""

import json
from datetime import datetime


LOG_PATTERN = "*/window*/exthost/anysphere.cursor-agent-host/Cursor Agent Host.*.log"
MOLTEN_PATTERN = "*.log"
SUCCESS = b"[managed_local_agent_retries] Request successful "
TURN_START = b"agent.turn.start "
TURN_OUTCOME = b"agent.turn.outcome "


def record_after(line, marker):
    _, found, rest = line.partition(marker)
    if not found:
        return None
    try:
        record = json.loads(rest)
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def timestamp(line):
    try:
        return datetime.fromisoformat(line.split(b" ", 1)[0].decode("ascii")).timestamp()
    except (UnicodeDecodeError, ValueError):
        return None


class LogFile:
    def __init__(self, identity):
        self.identity = identity
        self.offset = 0
        self.requests = set()
        self.turns = {}

    def read_line(self, line):
        _, _, message = line.partition(b" [info] ")
        if message.startswith(SUCCESS):
            record = record_after(message, SUCCESS)
            request = record.get("requestId") if record else None
            if isinstance(request, str) and request:
                self.requests.add(request)
            return
        for marker, kind in ((TURN_START, "start"), (TURN_OUTCOME, "outcome")):
            record = record_after(line, marker)
            if record is None:
                continue
            request = record.get("request_id")
            if kind == "outcome" and isinstance(request, str) and request:
                self.requests.add(request)
            conversation = record.get("conversation_id")
            when = timestamp(line)
            if isinstance(conversation, str) and conversation and when is not None:
                self.turns[conversation] = (when, kind)
            return


class CursorCompletions:
    def __init__(self, log_dir, molten_dir=None):
        self.sources = [(log_dir, LOG_PATTERN)]
        if molten_dir is not None:
            self.sources.append((molten_dir, MOLTEN_PATTERN))
        self.files = {}

    def scan(self):
        files = {}
        for folder, pattern in self.sources:
            for path in folder.glob(pattern):
                try:
                    stat = path.stat()
                    identity = (stat.st_dev, stat.st_ino)
                    state = self.files.get(path)
                    if state is None or identity != state.identity or stat.st_size < state.offset:
                        state = LogFile(identity)
                    if stat.st_size > state.offset:
                        with path.open("rb") as log:
                            log.seek(state.offset)
                            for line in log:
                                if not line.endswith(b"\n"):
                                    break
                                state.offset += len(line)
                                state.read_line(line.rstrip(b"\r\n"))
                except OSError:
                    if path in self.files:
                        files[path] = self.files[path]
                    continue
                files[path] = state
        self.files = files

    def completed(self, generations):
        """Turn ids, from hook generations, that the logs report as finished."""
        self.scan()
        found = set()
        for state in self.files.values():
            found.update(generations & state.requests)
        return found

    def idle(self, conversations):
        """Conversations whose last logged turn ended, with when it ended.

        Uses the last scan; call completed() first in each poll.
        """
        latest = {}
        for state in self.files.values():
            for conversation in conversations & state.turns.keys():
                turn = state.turns[conversation]
                if conversation not in latest or turn[0] > latest[conversation][0]:
                    latest[conversation] = turn
        return {conversation: when for conversation, (when, kind) in latest.items() if kind == "outcome"}
