"""Permission hook: ask on the tablet and give the agent its answer. Always exits 0.

Usage: ask.py <claude|codex|copilot>  (Cursor's CLI comes in as claude: see actual_source)
Reads the PermissionRequest JSON from stdin, registers it with the Glitch bus and
waits for the tablet. Prints the agent's decision only when the tablet answered;
in every other case (bus down, nobody answered, answered at the PC) it prints
nothing and the agent asks on the PC as usual.

A one-shot command-line run (`claude -p`, `codex exec`...) is not asked on the tablet:
another agent orchestrates it and nobody follows that run. The hook answers nothing at
once, the agent denies on its own, and the orchestrator decides what to do.
"""
import json
import sys
import time
import urllib.request

import pc_actions
from prompts import answered_input
from report import actual_source, folder_of, pick, session_of
from session_titles import AGENT_NAMES

BUS = "http://127.0.0.1:4747"
# The server keeps a request up to 600 s; the hooks are installed with 615.
WAIT = 605
DENY_MESSAGE = "Rechazado desde Glitch."


def call(method, path, body=None, timeout=3.0):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        BUS + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def tool_of(data):
    tool = pick(data, "tool_name", "toolName")
    tool_input = data.get("tool_input")
    if tool_input is None:
        tool_input = data.get("toolInput", data.get("toolArgs", data.get("tool_args")))
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except ValueError:
            pass
    return tool, tool_input


def request_of(source, data):
    tool, tool_input = tool_of(data)
    folder = folder_of(data)
    title = AGENT_NAMES.get(source, source)
    return {
        "source": source,
        "session": session_of(data),
        "parent": "",
        "title": f"{title} · {folder}" if folder else title,
        "project": folder,
        "session_title": pick(data, "session_title", "sessionTitle"),
        "tool": tool,
        "tool_call": pick(data, "tool_use_id", "toolUseId", "tool_call_id", "toolCallId"),
        "tool_input": tool_input,
        "origin": pc_actions.hook_origin(),
    }


def wait_for(prompt_id):
    deadline = time.monotonic() + WAIT
    failures = 0
    while time.monotonic() < deadline:
        try:
            state = call("GET", f"/ask/{prompt_id}?wait=1", timeout=4.0)
            failures = 0
        except Exception:
            failures += 1
            if failures >= 5:
                return None
            time.sleep(1)
            continue
        if state.get("status") != "pending":
            return state
    return None


def output(source, tool_input, answer):
    """The decision in the shape each agent reads, or None for no decision."""
    if not isinstance(answer, dict):
        return None
    if "answers" in answer:
        if source != "claude" or not isinstance(tool_input, dict):
            return None
        decision = {"behavior": "allow", "updatedInput": answered_input(tool_input, answer["answers"])}
    elif answer.get("decision") == "allow":
        decision = {"behavior": "allow"}
    elif answer.get("decision") == "deny":
        decision = {"behavior": "deny", "message": DENY_MESSAGE}
    else:
        return None
    if source == "copilot":
        if decision["behavior"] == "deny":
            decision["interrupt"] = False
        return decision
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}


def main():
    source = sys.argv[1] if len(sys.argv) > 1 else "claude"
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    data = json.loads(raw) if raw.strip() else {}
    if not isinstance(data, dict):
        return 0
    source = actual_source(source, data)
    if source is None or pc_actions.headless_run():
        return 0
    request = request_of(source, data)
    try:
        registered = call("POST", "/ask", request, timeout=3.0)
    except Exception:
        return 0
    prompt_id = registered.get("id")
    if not prompt_id:
        return 0
    state = wait_for(prompt_id)
    if not state or state.get("status") != "answered":
        return 0
    result = output(source, request["tool_input"], state.get("answer"))
    if result is not None:
        sys.stdout.write(json.dumps(result))
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
