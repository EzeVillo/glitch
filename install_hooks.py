"""Install Glitch hooks for Cursor, Claude Code, Codex and Copilot CLI."""
import json
import sys
from pathlib import Path

HOME = Path.home()
ROOT = Path(__file__).resolve().parent
# The Python that runs this installer is the one the hooks will use.
PYTHON = Path(sys.executable).as_posix()
REPORT = (ROOT / "report.py").as_posix()
ASK = (ROOT / "ask.py").as_posix()
WIN = f"{PYTHON} {REPORT}"
# The permission hook waits for the tablet (up to 600 s on the server) and then
# answers; past this the agent ends it and asks on the PC as usual.
ASK_TIMEOUT = 615
PERMISSION_EVENTS = {"PermissionRequest", "permissionRequest"}


def command(source, event):
    if event in PERMISSION_EVENTS:
        return f"{PYTHON} {ASK} {source}"
    return f"{WIN} {source} {event}"


def cursor():
    events = [
        "sessionStart",
        "sessionEnd",
        "beforeSubmitPrompt",
        "preToolUse",
        "postToolUse",
        "postToolUseFailure",
        "afterAgentResponse",
        "stop",
        "subagentStart",
        "subagentStop",
    ]
    path = HOME / ".cursor" / "hooks.json"
    hooks = {
        name: [{"command": command("cursor", name), "timeout": 5}]
        for name in events
    }
    path.write_text(json.dumps({"version": 1, "hooks": hooks}, indent=2) + "\n", encoding="utf-8")
    return path


def nested(source, events, async_hook=False):
    body = {}
    for name in events:
        hook = {"type": "command", "command": command(source, name), "timeout": 5}
        if async_hook and name not in PERMISSION_EVENTS:
            if name != "SessionEnd":
                hook["async"] = True
            hook["timeout"] = 3 if name in ("SessionEnd", "Interrupt") else 5
        if name in PERMISSION_EVENTS:
            hook["timeout"] = ASK_TIMEOUT
        body[name] = [{"hooks": [hook]}]
    return body


def claude():
    path = HOME / ".claude" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    events = [
        "SessionStart",
        "SessionEnd",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "PermissionRequest",
        "Notification",
        "Stop",
        "StopFailure",
        "SubagentStart",
        "SubagentStop",
    ]
    data["hooks"] = nested("claude", events)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def codex():
    events = [
        "SessionStart",
        "SessionEnd",
        "UserPromptSubmit",
        "PreModelRequest",
        "PostModelRequest",
        "PreToolUse",
        "PostToolUse",
        "PermissionRequest",
        "Stop",
        "Interrupt",
        "SubagentStart",
        "SubagentStop",
    ]
    path = HOME / ".codex" / "hooks.json"
    payload = {"description": "Glitch pet", "hooks": nested("codex", events, async_hook=True)}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def copilot():
    events = [
        "sessionStart",
        "sessionEnd",
        "userPromptSubmitted",
        "preToolUse",
        "postToolUse",
        "postToolUseFailure",
        "permissionRequest",
        "agentStop",
        "subagentStart",
        "subagentStop",
    ]
    folder = HOME / ".copilot" / "hooks"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "glitch.json"
    hooks = {
        name: [{
            "type": "command",
            "powershell": command("copilot", name),
            "timeoutSec": ASK_TIMEOUT if name in PERMISSION_EVENTS else 5,
        }]
        for name in events
    }
    path.write_text(json.dumps({"version": 1, "hooks": hooks}, indent=2) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    for installed in (cursor(), claude(), codex(), copilot()):
        print(installed)
