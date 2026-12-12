"""Small snapshots of provider limits used by the Glitch battery."""
import json
import math
from datetime import datetime
from pathlib import Path

CLAUDE_WINDOWS = {"five_hour": 5 * 60 * 60, "seven_day": 7 * 24 * 60 * 60, "spend_limit": None}


def number(value):
    if type(value) is int and value >= 0:
        return value
    if type(value) is float and value >= 0 and math.isfinite(value):
        return value
    return None


def quota_windows(limits, keys=CLAUDE_WINDOWS, percentage="used_percentage"):
    windows = []
    if not isinstance(limits, dict):
        return windows
    for key in keys:
        window = limits.get(key)
        if isinstance(window, dict) and (used := number(window.get(percentage))) is not None:
            minutes = number(window.get("window_minutes"))
            windows.append({
                "used_percentage": used,
                "resets_at": number(window.get("resets_at")),
                "window_seconds": minutes * 60 if minutes else CLAUDE_WINDOWS.get(key),
            })
    return windows


def codex_quota(transcript):
    if not transcript:
        return None
    # Hooks can run on long conversations. Only inspect the recent quota events.
    try:
        with Path(transcript).open("rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - 1024 * 1024))
            lines = handle.read(1024 * 1024).splitlines()
    except (OSError, ValueError):
        return None
    for line in reversed(lines):
        if b'"token_count"' not in line or b'"rate_limits"' not in line:
            continue
        try:
            record = json.loads(line)
            stamp = datetime.fromisoformat(record["timestamp"])
            message = record["payload"]
            limits = message.get("rate_limits")
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if stamp.tzinfo is None or record.get("type") != "event_msg" or message.get("type") != "token_count":
            continue
        if not isinstance(limits, dict) or limits.get("limit_id") not in (None, "codex"):
            continue
        windows = quota_windows(limits, ("primary", "secondary"), "used_percent")
        if windows:
            return {"battery_windows": windows, "battery_observed_at": stamp.timestamp()}
    return None
