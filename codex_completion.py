"""Read turn ends from Codex's session files.

Run without a window (`codex exec`), Codex exits before it runs its Stop, PostModelRequest
and SessionEnd hooks (seen on this PC on 2026-12-07 with codex 0.167): only the hooks of
the turn's start arrive. Every turn, in the app or not, writes task_started and
task_complete (also for a turn that failed) to its rollout file,
~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<thread id>.jsonl.
"""

import json
import time
from datetime import datetime

PATTERN = "*/*/*/rollout-*-{}.jsonl"
STARTS = {"task_started"}
ENDS = {"task_complete", "turn_aborted"}
# A thread whose file is not found yet is looked up again, but not more often than this.
RESCAN = 5.0
# An open turn whose file has not changed for this long was killed before task_complete.
STALL = 60.0


def turn_record(line):
    """(when, "start" | "end") for a turn record, or None."""
    if b'"event_msg"' not in line or b'"task_' not in line and b'"turn_aborted"' not in line:
        return None
    try:
        record = json.loads(line)
        kind = record["payload"]["type"]
        when = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).timestamp()
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if kind in STARTS:
        return when, "start"
    if kind in ENDS:
        return when, "end"
    return None


class Rollout:
    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.last = None
        self.mtime = 0.0

    def read(self):
        info = self.path.stat()
        self.mtime = info.st_mtime
        size = info.st_size
        if size < self.offset:
            self.offset, self.last = 0, None
        if size == self.offset:
            return
        with self.path.open("rb") as rollout:
            rollout.seek(self.offset)
            for line in rollout:
                if not line.endswith(b"\n"):
                    break
                self.offset += len(line)
                found = turn_record(line)
                if found:
                    self.last = found


class CodexCompletions:
    def __init__(self, sessions_dir):
        self.sessions_dir = sessions_dir
        self.rollouts = {}
        self.missed = {}

    def find(self, thread, now):
        if thread in self.rollouts:
            return self.rollouts[thread]
        if now - self.missed.get(thread, -RESCAN) < RESCAN:
            return None
        paths = sorted(self.sessions_dir.glob(PATTERN.format(thread)))
        if not paths:
            self.missed[thread] = now
            return None
        self.missed.pop(thread, None)
        self.rollouts[thread] = Rollout(paths[-1])
        return self.rollouts[thread]

    def idle(self, threads, now=None):
        """Threads whose last turn ended, with when it ended."""
        now = time.monotonic() if now is None else now
        ended = {}
        for thread in threads:
            rollout = self.find(thread, now)
            if rollout is None:
                continue
            try:
                rollout.read()
            except OSError:
                self.rollouts.pop(thread, None)
                continue
            if rollout.last and rollout.last[1] == "end":
                ended[thread] = rollout.last[0]
        for thread in set(self.rollouts) - set(threads):
            del self.rollouts[thread]
        return ended

    def stalled(self, threads, now=None):
        """Threads stuck on an open turn: the file stopped changing STALL seconds ago.

        `codex exec` can be killed before it writes task_complete. now is a wall
        clock, so a test can pretend the file is old.
        """
        now = time.time() if now is None else now
        stuck = set()
        for thread in threads:
            rollout = self.find(thread, time.monotonic())
            if rollout is None:
                continue
            try:
                rollout.read()
            except OSError:
                self.rollouts.pop(thread, None)
                continue
            if rollout.last and rollout.last[1] == "start" and now - rollout.mtime >= STALL:
                stuck.add(thread)
        return stuck
