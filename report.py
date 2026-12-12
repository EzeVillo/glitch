"""Forward one agent hook to the local Glitch bus. Always exits 0.

Usage: report.py <source> <event>
Reads the hook JSON from stdin and forwards only state metadata. When the bus does
not answer (restarting), the event is kept in pending-events.jsonl with its time, and
the bus applies it when it starts.
"""
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

import pc_actions
from prompts import input_hash
from quota import codex_quota, quota_windows
from session_titles import AGENT_NAMES, UUID

BUS = "http://127.0.0.1:4747/event"
# Frequent events that need not say how the agent was run (the session remembers it).
TOOL_EVENTS = {"pretooluse", "posttooluse", "posttoolusefailure", "premodelrequest", "postmodelrequest"}
PENDING = Path(__file__).resolve().parent / "pending-events.jsonl"
# Agents whose tool calls may end the turn without their PostToolUse (see main).
OPEN_CALL_SOURCES = {"codex"}


def pick(data, *keys):
    for key in keys:
        value = data.get(key)
        if value:
            return str(value)
    return ""


def session_of(data):
    found = pick(
        data,
        "conversation_id",
        "conversationId",
        "session_id",
        "sessionId",
        "generation_id",
        "generationId",
    )
    if found:
        return found
    transcript = pick(data, "transcript_path", "transcriptPath")
    match = UUID.search(transcript)
    return match.group(0) if match else ""


def folder_of(data):
    cwd = pick(data, "cwd")
    if not cwd:
        roots = data.get("workspace_roots") or data.get("workspaceRoots") or []
        if isinstance(roots, list) and roots:
            cwd = str(roots[0])
        elif isinstance(data.get("workspace"), dict):
            cwd = str(data["workspace"].get("current_dir") or "")
    cwd = cwd.rstrip("\\/")
    if not cwd:
        return ""
    return cwd.split("\\")[-1].split("/")[-1][:60]


def actual_source(source, data, env=None):
    """The agent that really ran the hook, or None when its copy must be ignored.

    The Cursor editor also runs Claude's hook file; its copy carries cursor_version.
    Cursor's CLI (`agent`, Grok Build inside) runs Claude's hook file too, and is the
    one that sets GROK_HOOK_EVENT for its hooks.
    """
    env = os.environ if env is None else env
    if source == "cursor":
        return source
    if data.get("cursor_version"):
        return None
    if source == "claude" and env.get("GROK_HOOK_EVENT"):
        return "cursor-cli"
    return source


# How each agent marks a tool call that keeps running after it returns: Claude Code's
# run_in_background (commands and subagents), Cursor's is_background, Copilot CLI's
# async/detached commands, Cursor CLI's block_until_ms of 0. Claude Code's Monitor
# always runs in the background.
BACKGROUND_FLAGS = ("run_in_background", "is_background", "background", "detach")
BACKGROUND_TOOLS = {"monitor"}
BACKGROUND_LABEL = 60
# A command that detaches what it starts, for agents without a flag of their own
# (Codex runs `Start-Process ... -WindowStyle Hidden`). Start-Process with -Wait, or
# one that only opens an address, leaves nothing running.
DETACHING = re.compile(
    r"\b(nohup|setsid|disown|Start-Job)\b|(?<![&|>])&\s*$"
    r"|\bStart-Process\b(?![^;|]*-Wait\b)(?!\s+(-FilePath\s+)?['\"]?https?:)",
    re.IGNORECASE)


def as_dict(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def still_running(response):
    """True when a tool's response says what it started is still running (Cursor CLI)."""
    response = as_dict(response)
    kind = str(response.get("type") or "")
    return kind.startswith("Background") or response.get("status") == "running"


def short_label(tool, tool_input):
    text = pick(tool_input, "command", "description", "prompt") or tool or "proceso"
    text = " ".join(text.split())
    return text if len(text) <= BACKGROUND_LABEL else text[: BACKGROUND_LABEL - 1].rstrip() + "…"


# Tools that stop something left running, and where each agent puts its id.
STOP_TOOLS = re.compile(r"(taskstop|killshell|kill_command\w*|stop_(bash|powershell|shell))$", re.IGNORECASE)
STOP_ID_KEYS = ("task_id", "shell_id", "shellId", "bash_id", "id")
SHELL_ID = re.compile(r"shellId:\s*([\w-]+)")
# Browser-pane calls that may stop on the desktop app's own dialog (a file or a site
# not allowed yet). Starting a dev server by name never asks.
PROMPTING_TOOLS = re.compile(r"claude_browser__(preview_start|navigate|request_access)$", re.IGNORECASE)


def background_id(response):
    """The id an agent gave to what it left running, to know when it is stopped."""
    found = as_dict(response)
    for key in ("backgroundTaskId", "task_id", "shellId", "shell_id"):
        if found.get(key) not in (None, ""):
            return str(found[key])
    match = SHELL_ID.search(str(found.get("textResultForLlm") or response or ""))
    return match.group(1) if match else ""


def stopped_ids(tool, tool_input):
    """The ids a stopping tool call names, or []."""
    if not STOP_TOOLS.search(tool or ""):
        return []
    tool_input = as_dict(tool_input)
    ids = [tool_input[key] for key in STOP_ID_KEYS if tool_input.get(key) not in (None, "")]
    listed = tool_input.get("task_ids")
    if isinstance(listed, list):
        ids += listed
    return [str(found) for found in ids]


# How an agent says a background task finished: Claude wakes its agent with a
# <task-notification>, Cursor CLI with "Background task "<id>" completed" and
# Copilot CLI with "Shell command "..." (shellId: <id>) has completed".
TASK_NOTICE = re.compile(
    r"<task-notification>.*?<task-id>\s*([\w-]+)\s*</task-id>"
    r"|Background task \"([\w-]+)\" completed"
    r"|\(shellId:\s*([\w-]+)\) has completed", re.S)


def finished_ids(prompt):
    """Background tasks that the prompt reports finished."""
    if not isinstance(prompt, str):
        return []
    return [next(part for part in found if part) for found in TASK_NOTICE.findall(prompt)]


def running_tasks(tasks):
    """What Cursor CLI's stop says is still running: [{"id", "label"}], or None."""
    if not isinstance(tasks, list):
        return None
    running = []
    for task in tasks:
        if isinstance(task, dict) and str(task.get("status") or "running") == "running":
            label = short_label("", {"command": task.get("command") or task.get("description")})
            running.append({"id": str(task.get("id") or ""), "label": label})
    return running


def may_prompt(tool, tool_input):
    if not PROMPTING_TOOLS.search(tool or ""):
        return False
    return not (tool.lower().endswith("preview_start") and as_dict(tool_input).get("name"))


def background_label(tool, tool_input, response=None):
    """What a tool call left running after it returned, in a few words, or ""."""
    tool_input = as_dict(tool_input)
    if not tool_input:
        return ""
    flagged = any(tool_input.get(flag) is True for flag in BACKGROUND_FLAGS)
    flagged = flagged or tool_input.get("mode") == "async" or tool_input.get("block_until_ms") == 0
    command = tool_input.get("command")
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    detached = isinstance(command, str) and bool(DETACHING.search(command))
    if not (flagged or detached or still_running(response) or tool.lower() in BACKGROUND_TOOLS):
        return ""
    return short_label(tool, tool_input)


def main():
    source = sys.argv[1] if len(sys.argv) > 1 else "agent"
    event = sys.argv[2] if len(sys.argv) > 2 else ""
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    if not event:
        event = str(data.get("hook_event_name") or data.get("hookEventName") or "")
    source = actual_source(source, data)
    if source is None:
        sys.stdout.write("{}")
        return 0
    parent = pick(
        data,
        "parent_conversation_id",
        "parentConversationId",
        "parent_session_id",
        "parentSessionId",
        "parentAgentId",
        "parent_agent_id",
    )
    title = AGENT_NAMES.get(source, source)
    folder = folder_of(data)
    if folder:
        title = f"{title} · {folder}"
    payload = {
        "source": source,
        "event": event,
        "session": session_of(data),
        "parent": parent,
        "title": title,
        "project": folder,
        "session_title": pick(data, "session_title", "sessionTitle", "conversation_title", "conversationTitle"),
        "tool": pick(data, "tool_name", "toolName"),
        "tool_call": pick(data, "tool_use_id", "toolUseId", "tool_call_id", "toolCallId"),
    }
    if event.lower() in ("posttooluse", "posttoolusefailure"):
        tool_input = data.get("tool_input", data.get("toolInput", data.get("toolArgs")))
        payload["tool_input_hash"] = input_hash(tool_input)
        if event.lower() == "posttooluse":
            response = data.get("tool_response", data.get("toolResponse", data.get("toolResult")))
            launched = background_label(payload["tool"], tool_input, response)
            if launched:
                payload["background"] = launched
                payload["background_id"] = background_id(response)
            stopped = stopped_ids(payload["tool"], tool_input)
            if stopped:
                payload["stopped"] = stopped
    elif event.lower() == "pretooluse" and may_prompt(
            payload["tool"], data.get("tool_input", data.get("toolInput"))):
        payload["may_prompt"] = True
    elif event.lower() == "pretooluse" and source in OPEN_CALL_SOURCES:
        # Codex returns from a long command while it still runs, and then never sends
        # its PostToolUse: the bus keeps the call open to know what was left running.
        tool_input = as_dict(data.get("tool_input", data.get("toolInput")))
        payload["running"] = short_label(payload["tool"], tool_input)
    if event.lower() in ("userpromptsubmit", "userpromptsubmitted"):
        finished = finished_ids(pick(data, "prompt"))
        if finished:
            payload["finished"] = finished
    if event.lower() == "stop":
        tasks = running_tasks(data.get("backgroundTasks", data.get("background_tasks")))
        if tasks is not None:
            payload["running_tasks"] = tasks
    if event.lower() == "notification":
        payload["notification"] = pick(data, "notification_type", "notificationType")
    # Which process and window the chat lives in, for "Ir al chat" (a few ms).
    # For Codex, also its own process: run without a window it never sends its Stop.
    payload["origin"] = pc_actions.hook_origin(pc_actions.CODEX_EXES if source == "codex" else ())
    # Run once from a command line, or from another agent's shell (that agent is
    # orchestrating it): it shows inside that chat and finishes without sound.
    hints = pc_actions.launcher_hints()
    if hints:
        payload["launchers"] = hints
    # A Remote Control session runs with --print too, but someone follows it.
    kind = pc_actions.run_kind() if event.lower() not in TOOL_EVENTS else ""
    if kind == "headless":
        payload["headless"] = True
    elif kind == "remote":
        payload["remote_control"] = True
    windows = quota_windows(data.get("rate_limits") or data.get("rateLimits"))
    if windows:
        payload["battery_windows"] = windows
    if source == "codex" and event.lower() in {"userpromptsubmit", "postmodelrequest", "stop"}:
        snapshot = codex_quota(pick(data, "transcript_path", "transcriptPath"))
        if snapshot:
            payload.update(snapshot)
    if source == "cursor":
        payload["generation"] = pick(data, "generation_id", "generationId", "generationUUID")
    send(payload)
    sys.stdout.write("{}")
    return 0


def send(payload):
    at = time.time()
    try:
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(BUS, data=body, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=0.4).read()
    except Exception:
        keep(payload, at)


def keep(payload, at):
    """The bus is down: leave the event for it, so a restart loses no state."""
    try:
        with open(PENDING, "a", encoding="utf-8") as out:
            out.write(json.dumps({**payload, "at": at}, ensure_ascii=False) + "\n")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.stdout.write("{}")
        sys.exit(0)
