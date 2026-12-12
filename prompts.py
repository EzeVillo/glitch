"""Permission requests and questions waiting for an answer on the tablet.

A hook (ask.py) registers a request and keeps polling it until the tablet answers,
the PC answers first (the request is withdrawn) or time runs out. A hook that stops
polling was ended by its agent, so its card leaves the tablet.
"""
import hashlib
import json
from uuid import uuid4

# A hook polls about once a second; one silent for this long is gone.
ABANDONED_AFTER = 5
# Finished requests are kept a moment so a late poll still learns its answer.
KEEP_FINISHED = 60
MAX_DETAIL = 400
MAX_OPTIONS = 4
MAX_QUESTIONS = 4
DETAIL_KEYS = ("command", "cmd", "file_path", "filePath", "path", "url", "pattern", "query", "prompt", "description")


def input_hash(tool_input):
    """The same short fingerprint for a tool's input in PermissionRequest and PostToolUse."""
    if tool_input in (None, "", {}):
        return ""
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except ValueError:
            pass
    text = json.dumps(tool_input, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def clip(text, limit=MAX_DETAIL):
    text = " ".join(str(text).split()) if "\n" not in str(text) else str(text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def tool_detail(tool, tool_input):
    """What the card shows about a request: the command, the file, the address…"""
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except ValueError:
            return clip(tool_input)
    if not isinstance(tool_input, dict):
        return ""
    for key in DETAIL_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return clip(value)
    if not tool_input:
        return ""
    return clip(json.dumps(tool_input, ensure_ascii=False, separators=(", ", ": ")))


def questions_of(tool_input):
    """Claude Code's AskUserQuestion input as cards the tablet can answer, or None.

    Each question needs a text and 1 to 4 distinct option labels (the label is the
    answer Claude Code expects back). Anything else stays a question for the PC.
    """
    if not isinstance(tool_input, dict):
        return None
    raw = tool_input.get("questions")
    if not isinstance(raw, list) or not 0 < len(raw) <= MAX_QUESTIONS:
        return None
    result = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        text = item.get("question")
        options = item.get("options")
        if not isinstance(text, str) or not text.strip() or not isinstance(options, list):
            return None
        if not 0 < len(options) <= MAX_OPTIONS:
            return None
        labels = []
        for option in options:
            label = option.get("label") if isinstance(option, dict) else None
            if not isinstance(label, str) or not label.strip() or label in labels:
                return None
            labels.append(label)
        result.append({
            "question": text,
            "header": item.get("header") if isinstance(item.get("header"), str) else "",
            "options": labels,
            "multi": item.get("multiSelect") is True,
        })
    return result


def answered_input(tool_input, answers):
    """AskUserQuestion's input with the answers Claude Code reads (question -> label;
    several labels of a multiple choice joined by commas)."""
    return {**tool_input, "answers": answers}


class Prompts:
    """Not thread-safe by itself: the server calls it with its lock held."""

    def __init__(self):
        self.items = {}

    def add(self, sid, source, kind, agent, title, tool, label, detail, questions, digest, now, timeout):
        prompt_id = uuid4().hex[:12]
        self.items[prompt_id] = {
            "id": prompt_id,
            "sid": sid,
            "source": source,
            "kind": kind,
            "agent": agent,
            "title": title,
            "tool": tool.lower(),
            "label": label,
            "detail": detail,
            "questions": questions or [],
            "hash": digest,
            "created": now,
            "deadline": now + timeout,
            "polled": now,
            "status": "pending",
            "answer": None,
            "finished": None,
        }
        return prompt_id

    def finish(self, prompt, status, answer=None, now=0.0):
        if prompt["status"] == "pending":
            prompt.update(status=status, answer=answer, finished=now)
            return True
        return False

    def pending(self):
        return sorted(
            (item for item in self.items.values() if item["status"] == "pending"),
            key=lambda item: item["created"],
        )

    def expire(self, now):
        """Drop abandoned and late requests; forget old finished ones. Returns the
        requests that just ended."""
        ended = []
        for prompt_id, item in list(self.items.items()):
            if item["status"] == "pending":
                if now - item["polled"] > ABANDONED_AFTER:
                    self.finish(item, "abandoned", now=now)
                    ended.append(item)
                elif now >= item["deadline"]:
                    self.finish(item, "expired", now=now)
                    ended.append(item)
            elif now - item["finished"] > KEEP_FINISHED:
                del self.items[prompt_id]
        return ended

    def withdraw(self, sid, tool="", digest="", now=0.0):
        """The PC answered first. With a tool, only that request (by input when known)."""
        matches = [item for item in self.pending() if item["sid"] == sid]
        if tool:
            same_tool = [item for item in matches if item["tool"] == tool.lower()]
            by_input = [item for item in same_tool if digest and item["hash"] == digest]
            matches = by_input or (same_tool if len(same_tool) == 1 or not digest else [])
        for item in matches:
            self.finish(item, "withdrawn", now=now)
        return len(matches)
