"""Glitch state bus. The tablet serves the page; this process reports state."""
import hmac
import io
import json
import os
import secrets
import socket
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from uuid import uuid4

import chat_links
import launcher
import monitor
import pc_actions
import task_manager
from copilot_quota import copilot_quota
from claude_interrupts import ClaudeInterrupts
from codex_completion import CodexCompletions
from cursor_completion import CursorCompletions
from prompts import Prompts, answered_input, clip, input_hash, questions_of, tool_detail
from quota import number
from session_titles import AGENT_NAMES, native_title, short_title

PORT = 4747
DISCOVERY_PORT = 4748
# For the tablet on the USB cable, through monitor.py's tunnel. 4750 is the extra monitor's.
CABLE_PORT = 4751
ROOT = Path(__file__).resolve().parent
HTML = ROOT / "glitch.html"
EVENT_LOG = ROOT / "events.log"
EVENT_LOG_LIMIT = 2_000_000
KEY_FILE = ROOT / ".glitch-key"
# The chats and quotas, saved on every change, so a restart does not forget them.
STATE_FILE = ROOT / "glitch-state.json"
# Events the hooks could not send while this bus was down (see report.py).
PENDING_FILE = ROOT / "pending-events.jsonl"
PENDING_MAX_AGE = 24 * 3600
# A replayed event older than this changes the state silently: no sound for it.
REPLAY_CUE_AGE = 60
SAVE_LOCK = threading.Lock()
REPLAY = threading.local()
LOCK = threading.Lock()
# Wakes the hooks waiting for an answer whenever a request changes.
CHANGED = threading.Condition(LOCK)

SESSIONS = {}
ENDED_SESSIONS = deque(maxlen=128)
BATTERY = {}
COPILOT_REFRESH = threading.Event()
CUE_STREAM = uuid4().hex
CUE_IDS = count(1)
CUES = deque(maxlen=32)
PROMPTS = Prompts()
# sid -> what its hooks told about their processes and console, to find the chat's window.
ORIGINS = {}
# sid -> the attention (its "updated") the user already took to the PC.
ACKED = {}
AWAY = {"since": None, "locked": False}

# How long a request waits on the tablet. The hooks are installed with a bit more.
ASK_TIMEOUT = 600
# Codex and Copilot may hold their own prompt while the hook waits, so their requests
# go to the tablet only when nobody is at the PC.
WAIT_FOR_PC_SOURCES = {"codex", "copilot"}
PRESENT_IDLE = 60
# A request the agent may settle by itself (an "allow all" mode) shows as attention
# only if the agent is still waiting after this long.
LATE_ATTENTION = 2.5
# Housekeeping tools of the Copilot app that ask the hook but never the user.
QUIET_TOOLS = {"rename_session", "report_intent", "update_todo"}
# After "Me voy", how long Windows may take to lock the PC.
AWAY_GRACE = 5
TOOL_NAMES = {
    "bash": "Ejecutar un comando",
    "powershell": "Ejecutar un comando",
    "shell": "Ejecutar un comando",
    "exec_command": "Ejecutar un comando",
    "edit": "Editar un archivo",
    "multiedit": "Editar un archivo",
    "write": "Escribir un archivo",
    "create": "Crear un archivo",
    "apply_patch": "Aplicar un cambio",
    "notebookedit": "Editar un notebook",
    "webfetch": "Abrir una página",
    "fetch": "Abrir una página",
    "websearch": "Buscar en la web",
    "read": "Leer un archivo",
    "askuserquestion": "Te pregunta",
    "exitplanmode": "Aprobar el plan",
}

LABELS = {
    "idle": ("Disponible", "Preparado para recibir una tarea."),
    "work": ("Trabajando", "Procesamiento activo."),
    "attention": ("Requiere tu atención", "Hay algo que necesita tu intervención."),
    "done": ("Tarea finalizada", "El resultado quedó listo."),
    "background": ("En segundo plano", "Terminó su turno, pero dejó algo corriendo."),
    "offline": ("Desconectado", "Sin conexión con el agente."),
}
USER_EVENTS = {"beforesubmitprompt", "userpromptsubmit", "userpromptsubmitted"}
QUESTION_TOOLS = {"askquestion", "askuserquestion", "ask_user", "request_user_input", "exitplanmode"}
ATTENTION_EVENTS = {"permissionrequest", "question"}
# Claude Code's Notification hook: only these kinds wait for you; the rest (idle_prompt,
# auth_success…) say nothing about the session's state.
PROMPT_NOTIFICATIONS = {"permission_prompt", "elicitation_dialog"}
# A tool whose own dialog may wait for you without any permission hook (the desktop
# app's browser pane asks before opening a file or a site). report.py marks the calls
# that may show one; still unanswered after this long, the session needs you.
SLOW_PROMPT_WAIT = 6
END_EVENTS = {"sessionend"}
DONE_EVENTS = {"stop", "agentstop", "interrupt", "afteragentresponse"}
# A turn that ended on an API error (Claude Code sends StopFailure instead of Stop):
# nothing is running any more, but there is no result to announce.
FAILED_EVENTS = {"stopfailure"}
IDLE_EVENTS = {"sessionstart"}
SUBAGENT_EVENTS = {"subagentstart", "subagentstop"}
TOOL_RESULTS = {"posttooluse", "posttoolusefailure"}
LATE_ACTIVITY_EVENTS = TOOL_RESULTS | SUBAGENT_EVENTS
RESUME_EVENTS = USER_EVENTS | {"premodelrequest"}
ACTIVE_STATES = {"work", "attention"}
# A turn that ended: "background" when it left processes running (a server, tests,
# a subagent) that may wake the agent again, "done" otherwise. Both announce the end.
FINISHED_STATES = {"done", "background"}
# A finished task stays visible until there is new activity, even if another
# session opens (idle) after it. Something still running in the background ranks
# below any chat that is working: it is not known to be busy.
# Something still running outranks a finished turn, but not a working one.
STATE_PRIORITY = {"attention": 4, "work": 3, "background": 2, "done": 1}
# What a session remembers it left running, for the tablet's detail.
BACKGROUND_KEEP = 3
# Agents whose wake-up prompt names the background task that finished (report.py
# reads it): what else they left running stays across turns.
FINISH_NOTICE_SOURCES = {"claude", "cursor-cli", "copilot"}
CRITICAL_BATTERY_USED = 90
# A quota not read again in this long is no longer trusted: the battery shows unknown.
QUOTA_FRESH = 5 * 60
CURSOR_IDLE_GRACE = 15
# Codex writes a turn's start before its hooks arrive, so a shorter wait is enough.
CODEX_IDLE_GRACE = 5
# How long a finished task is shown before Glitch goes back to idle.
DONE_TIMEOUT = 10 * 60
# How long a turn that left something running is shown before going back to idle.
# Long enough for a build or a test run to wake the agent again.
BACKGROUND_TIMEOUT = 60 * 60


def battery_level(used):
    if used is None:
        return "unknown"
    if used >= 100:
        return "empty"
    if used >= CRITICAL_BATTERY_USED:
        return "critical"
    if used >= 60:
        return "low"
    return "normal"


def record_battery(source, payload, now):
    windows = []
    supplied = payload.get("battery_windows")
    if isinstance(supplied, list):
        for item in supplied:
            if isinstance(item, dict) and (used := number(item.get("used_percentage"))) is not None:
                duration = number(item.get("window_seconds")) or float("inf")
                windows.append((used, number(item.get("resets_at")), duration))
    elif (used := number(payload.get("battery_used"))) is not None:
        windows.append((used, None, float("inf")))

    observed = number(payload.get("battery_observed_at"))
    observed = now if observed is None else min(observed, now)
    if windows and (source not in BATTERY or observed >= BATTERY[source][0]):
        BATTERY[source] = (observed, windows)


def current_battery(windows, now):
    active = [window for window in windows if window[1] is None or now < window[1]]
    selected = min(active, key=lambda window: (window[2], -window[0]), default=None)
    level = battery_level(selected[0] if selected else None)
    if level != "empty" and any(used >= CRITICAL_BATTERY_USED for used, _, _ in active):
        return "critical"
    return level


def fresh_quotas(now):
    """source -> windows, for the quotas read in the last QUOTA_FRESH seconds."""
    return {source: windows for source, (observed, windows) in BATTERY.items()
            if now - observed <= QUOTA_FRESH}


def current_batteries(now):
    return {source: current_battery(windows, now) for source, windows in fresh_quotas(now).items()}


def quota_app(source):
    """The launcher app whose icon stands for an agent's quota; "" for none."""
    return source if source in launcher.BY_ID else CHAT_APPS.get(source, "")


def quota_panel(main, now):
    """What the tablet's battery shows: whose quota it is (main), and the other
    agents' fresh quotas for the list a tap opens, the most recent first."""
    quotas = fresh_quotas(now)
    others = []
    for source in sorted(quotas, key=lambda source: -BATTERY[source][0]):
        rings = quota_rings(quotas[source], now)
        if source != main and rings:
            others.append({
                "app": quota_app(source),
                "agent": AGENT_NAMES.get(source) or source[:24],
                "battery": current_battery(quotas[source], now),
                "windows": rings,
            })
    return {
        "battery": current_battery(quotas[main], now) if main in quotas else "unknown",
        "windows": quota_rings(quotas[main], now) if main in quotas else [],
        "quota_app": quota_app(main) if main else "",
        "quota_agent": (AGENT_NAMES.get(main) or main[:24]) if main else "",
        "quotas": others,
    }


def window_label(seconds):
    if seconds is None or seconds == float("inf") or seconds <= 0:
        return "gasto"
    hours = seconds / 3600
    if hours < 22:
        return f"{max(1, int(round(hours)))}h"
    days = seconds / 86400
    if days < 2:
        return "1d"
    if 6 <= days <= 8:
        return "1 sem"
    if days < 20:
        return f"{int(round(days))}d"
    if days < 45:
        return "1 mes"
    return f"{max(2, int(round(days / 30)))} mes"


def quota_rings(windows, now):
    active = [window for window in windows if window[1] is None or now < window[1]]
    active.sort(key=lambda window: (window[2], -window[0]))
    return [{"used": window[0], "label": window_label(window[2])} for window in active]


def copilot_quota_loop():
    next_read = 0.0
    while True:
        COPILOT_REFRESH.wait()
        time.sleep(max(0, next_read - time.monotonic()))
        COPILOT_REFRESH.clear()
        window = copilot_quota()
        if window:
            with LOCK:
                record_battery("copilot", {"battery_windows": [window]}, time.time())
        next_read = time.monotonic() + 30


def session_key(payload):
    event = str(payload.get("event") or "").lower()
    parent = str(payload.get("parent") or "")
    session = str(payload.get("session") or "")
    source = str(payload.get("source") or "agent")
    if "subagent" in event and parent:
        return f"{source}:{parent}"
    return f"{source}:{session or parent or 'default'}"


def add_cue(kind, label=""):
    if getattr(REPLAY, "quiet", False):
        return
    cue = {"id": next(CUE_IDS), "type": kind}
    if label:
        cue["label"] = label
    CUES.append(cue)


def record_completion(item):
    # A one-shot command-line run (another agent orchestrating it) finishes quietly.
    if item.get("headless") or helper_counts().get(item.get("id")):
        return
    source = item["source"]
    session = item["id"].partition(":")[2]
    agent = AGENT_NAMES.get(source) or source[:24]
    title = item["session_title"] or native_title(source, session) or item["project"]
    label = f"{agent} - {title}" if title else agent
    if item.get("state") == "background":
        label += " · sigue en segundo plano"
    add_cue("done", label)


def launcher_of(sid, hints=(), by_process=True):
    """The chat that launched a one-shot command-line run, or "".

    hints: sessions named by the run's environment (each agent names its own session
    there for the commands it runs); the first one Glitch knows wins. Otherwise its
    agent's process is among the run's ancestor agents: the nearest one wins, and among
    chats of one process (an editor's), the one working, then the most recent.
    Call with LOCK held."""
    for hint in hints:
        item = SESSIONS.get(hint) if isinstance(hint, str) else None
        if hint != sid and item and item.get("launcher") != sid:
            return hint
    if not by_process:
        return ""
    agents = (ORIGINS.get(sid) or {}).get("agents") or []
    best = None
    for other, item in SESSIONS.items():
        own = (ORIGINS.get(other) or {}).get("agents") or []
        if other == sid or not own or item.get("launcher") == sid:
            continue
        if own[0] not in agents[1:]:
            continue
        key = (agents.index(own[0], 1), item["state"] not in ACTIVE_STATES, -item["updated"])
        if best is None or key < best[0]:
            best = (key, other)
    return best[1] if best else ""


def helper_counts():
    """chat id -> how many command-line runs it launched are still working. Call with LOCK held."""
    counts = {}
    for item in SESSIONS.values():
        parent = launched_by(item) if item.get("headless") else ""
        if parent and item["state"] in ACTIVE_STATES:
            counts[parent] = counts.get(parent, 0) + 1
    return counts


def shown_state(item, helpers):
    """A chat waiting on runs it launched is still working, though its turn ended."""
    if item["state"] not in ACTIVE_STATES and helpers.get(item["id"]):
        return "work"
    return item["state"]


def launched_by(item):
    """The chat that launched this one, while Glitch still knows it. Call with LOCK held."""
    parent = item.get("launcher") or ""
    return parent if parent in SESSIONS else ""


def expire_done(now):
    """Turn finished tasks older than DONE_TIMEOUT (BACKGROUND_TIMEOUT when they left
    something running) into idle. Call with LOCK held."""
    timeouts = {"done": DONE_TIMEOUT, "background": BACKGROUND_TIMEOUT}
    for sid, item in SESSIONS.items():
        timeout = timeouts.get(item["state"])
        if timeout is not None and now - item["updated"] >= timeout:
            SESSIONS[sid] = {**item, "state": "idle", "updated": now, "launched": [], "open_calls": {}}


def matches_request(previous, call, tool):
    if previous["call"] and call:
        return previous["call"] == call
    return not previous["tool"] or not tool or previous["tool"] == tool


def on_event(payload, at=None):
    """Apply a hook's event. at: when it happened, for an event replayed later."""
    source = str(payload.get("source") or "agent")
    event = str(payload.get("event") or "").lower()
    tool = str(payload.get("tool") or "").lower().rsplit(".", 1)[-1]
    call = str(payload.get("tool_call") or "")
    if event == "pretooluse" and tool in QUESTION_TOOLS:
        event = "question"
    if event == "notification":
        if str(payload.get("notification") or "") not in PROMPT_NOTIFICATIONS:
            return
        event = "permissionrequest"
    generation = ""
    if source == "cursor" and event not in SUBAGENT_EVENTS:
        generation = str(payload.get("generation") or "")
        # Cursor sends a tool's hooks with the chat's own id as generation: no turn of
        # its own. Taken as one, it retires the real turn and its Stop is then ignored.
        if generation == str(payload.get("session") or ""):
            generation = ""
    with LOCK:
        now = at or time.time()
        record_battery(source, payload, now)
        if event == "quota":
            return
        if source == "copilot":
            COPILOT_REFRESH.set()
        expire_done(now)
        sid = session_key(payload)
        if isinstance(payload.get("origin"), dict):
            ORIGINS[sid] = payload["origin"]
        withdraw_answered(sid, event, tool, str(payload.get("tool_input_hash") or ""), now)
        # A close can be followed by a delayed Stop for the same session.
        if sid in ENDED_SESSIONS:
            if event not in IDLE_EVENTS | USER_EVENTS:
                return
            ENDED_SESSIONS.remove(sid)
        # Some hooks report a different id on close. Only redirect an unambiguous close:
        # with an id of its own it must come from the same folder, so a stray close
        # never ends another chat.
        if event in END_EVENTS | DONE_EVENTS and sid not in SESSIONS and not generation:
            same = [item for item in SESSIONS.values() if item["source"] == source]
            closing = short_title(payload.get("project"))
            if len(same) == 1 and (
                not payload.get("session") or (closing and closing == same[0]["project"])
            ):
                sid = same[0]["id"]
            elif same and not (payload.get("session") or payload.get("parent")):
                return
        previous = SESSIONS.get(sid) or {}
        previous_state = previous.get("state")
        session_title = short_title(payload.get("session_title")) or previous.get("session_title", "")
        project = short_title(payload.get("project")) or previous.get("project", "")
        # A Remote Control session is a chat someone follows from claude.ai or the app,
        # though it runs with --print: never orchestrated, even if marked so before.
        remote = bool(payload.get("remote_control") or previous.get("remote_control"))
        headless = not remote and bool(payload.get("headless") or previous.get("headless"))
        hints = payload.get("launchers") if isinstance(payload.get("launchers"), list) else ()
        # Launched from another chat's shell: that chat orchestrates it, whatever its flags.
        parent = "" if remote else previous.get("launcher", "")
        if not parent and not remote and (headless or hints):
            parent = launcher_of(sid, hints, by_process=headless)
        headless = headless or bool(parent)
        if event in END_EVENTS:
            if previous_state in ACTIVE_STATES:
                record_completion({**previous, "session_title": session_title, "project": project,
                                   "headless": headless})
            SESSIONS.pop(sid, None)
            if previous:
                ENDED_SESSIONS.append(sid)
            return
        current_generation = previous.get("generation", "")
        retired = previous.get("retired_generations", set())
        new_generation = bool(generation and generation != current_generation)
        if generation in retired or (current_generation and new_generation and event in DONE_EVENTS):
            return
        # SessionStart also fires on resume and compaction: it must not reset a
        # known session that is working or has a finished result to show.
        if event in IDLE_EVENTS and (current_generation or previous_state in ACTIVE_STATES | FINISHED_STATES):
            return
        # A subagent finishing says nothing new is running: a late one from a
        # session that is not working (or unknown after a restart) is ignored.
        if event == "subagentstop" and previous_state not in ACTIVE_STATES:
            return
        # Likewise a failed turn only matters to a session still shown as working.
        if event in FAILED_EVENTS and previous_state not in ACTIVE_STATES:
            return
        if previous_state in FINISHED_STATES and not new_generation:
            if generation and event not in USER_EVENTS:
                return
            if event in LATE_ACTIVITY_EVENTS:
                return
        if new_generation and current_generation:
            retired.add(current_generation)
        pending = previous.get("pending") if not new_generation else None
        # What the agent left running. A turn that starts after one that ended (the
        # user wrote, or a finished process woke the agent) starts with nothing, except
        # launches of agents that say which one finished: those stay until it does.
        # Late hooks of the turn that ended (Cursor's stop after afterAgentResponse) keep it.
        fresh = previous_state in FINISHED_STATES | {"idle"} and event not in DONE_EVENTS
        launched = [] if fresh else list(previous.get("launched") or [])
        launched_ids = {} if fresh else dict(previous.get("launched_ids") or {})
        if fresh and payload.get("source") in FINISH_NOTICE_SOURCES:
            launched_ids = dict(previous.get("launched_ids") or {})
            launched = list(launched_ids.values())[-BACKGROUND_KEEP:]
        for finished in payload.get("finished") or []:
            gone = launched_ids.pop(str(finished), None)
            if gone in launched:
                launched.remove(gone)
        # Cursor CLI's stop lists what is still running: that is the truth.
        if event in DONE_EVENTS and isinstance(payload.get("running_tasks"), list):
            launched_ids = {task["id"] or f"task{index}": task["label"]
                            for index, task in enumerate(payload["running_tasks"])}
            launched = list(launched_ids.values())[-BACKGROUND_KEEP:]
        label = str(payload.get("background") or "")
        if label and event in TOOL_RESULTS:
            launched = (launched + [label])[-BACKGROUND_KEEP:]
            if payload.get("background_id"):
                launched_ids[str(payload["background_id"])] = label
        # A launch stopped in the same turn leaves nothing running.
        if event in TOOL_RESULTS and isinstance(payload.get("stopped"), list):
            for stopped in payload["stopped"]:
                gone = launched_ids.pop(str(stopped), None)
                if gone in launched:
                    launched.remove(gone)
        # Calls that started and have not returned (only for agents that may leave
        # them so, see report.py). At the turn's end they are still running.
        open_calls = {} if fresh else dict(previous.get("open_calls") or {})
        if event == "pretooluse" and payload.get("running"):
            open_calls[call or f"{tool}:{len(open_calls)}"] = {"tool": tool, "label": str(payload["running"])}
        elif event in TOOL_RESULTS and open_calls:
            # Without an id, the latest call of that tool returned: an earlier one that
            # never did is the one left running.
            key = call if call in open_calls else next(
                (key for key, entry in reversed(open_calls.items()) if entry["tool"] == tool), None)
            open_calls.pop(key, None)
        if event in ATTENTION_EVENTS:
            state = "attention"
            if pending and matches_request(pending, call, tool):
                call = call or pending["call"]
                tool = tool or pending["tool"]
            else:
                add_cue(state)
        elif event in DONE_EVENTS:
            launched, open_calls = left_running({"launched": launched, "open_calls": open_calls}), {}
            state = finished_state({"launched": launched})
        elif event in FAILED_EVENTS:
            state = "idle"
        elif pending and event not in RESUME_EVENTS and (
            event not in TOOL_RESULTS or not matches_request(pending, call, tool)
        ):
            return
        elif event in IDLE_EVENTS:
            state = "idle"
        else:
            state = "work"
        title = str(payload.get("title") or source)[:80]
        SESSIONS[sid] = {
            "id": sid,
            "source": source,
            "state": state,
            "title": title,
            "session_title": session_title,
            "project": project,
            "updated": now,
            # When its current stretch of work began, for "trabajando hace X".
            "started": previous.get("started", now) if previous_state in ACTIVE_STATES else now,
            "generation": generation or current_generation,
            "retired_generations": retired,
            "pending": {"call": call, "tool": tool} if state == "attention" else None,
            "launched": launched,
            "launched_ids": launched_ids,
            "open_calls": open_calls,
            "headless": headless,
            "launcher": parent,
            "remote_control": remote,
        }
        if state in FINISHED_STATES and (previous_state not in FINISHED_STATES or new_generation):
            record_completion(SESSIONS[sid])


def save_state():
    """Write the chats, their windows and the quotas to STATE_FILE."""
    with LOCK:
        data = {
            "saved_at": time.time(),
            "sessions": [{**item, "retired_generations": sorted(item.get("retired_generations") or ())}
                         for item in SESSIONS.values()],
            "ended": list(ENDED_SESSIONS),
            "origins": ORIGINS,
            "battery": BATTERY,
        }
        text = json.dumps(data, ensure_ascii=False)
    with SAVE_LOCK:
        temporary = STATE_FILE.with_suffix(".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, STATE_FILE)


def load_state():
    """Restore what save_state wrote. Returns when it was saved (0 without a file)."""
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0.0
    with LOCK:
        for item in data.get("sessions") or []:
            if isinstance(item, dict) and item.get("id"):
                SESSIONS[item["id"]] = {**item, "retired_generations": set(item.get("retired_generations") or ())}
        ENDED_SESSIONS.extend(data.get("ended") or [])
        ORIGINS.update(data.get("origins") or {})
        for source, (observed, windows) in (data.get("battery") or {}).items():
            BATTERY[source] = (observed, [tuple(window) for window in windows])
    return number(data.get("saved_at")) or 0.0


def drain_pending(since):
    """Apply, in order, the events the hooks kept while the bus was down. Events from
    before the last save were already seen (a hook that timed out on a busy bus).
    Returns how many were applied."""
    replaying = PENDING_FILE.with_suffix(".replaying")
    try:
        if PENDING_FILE.exists():
            if replaying.exists():
                # A drain that did not finish: keep its events too.
                with open(replaying, "a", encoding="utf-8") as out:
                    out.write(PENDING_FILE.read_text(encoding="utf-8"))
                PENDING_FILE.unlink()
            else:
                os.replace(PENDING_FILE, replaying)
        if not replaying.exists():
            return 0
        lines = replaying.read_text(encoding="utf-8").splitlines()
    except OSError:
        # A hook is still writing it: the next drain takes it.
        return 0
    now = time.time()
    events = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        at = number(event.get("at")) if isinstance(event, dict) else None
        if at and since < at <= now and now - at <= PENDING_MAX_AGE:
            events.append((at, event))
    events.sort(key=lambda found: found[0])
    for at, event in events:
        REPLAY.quiet = now - at > REPLAY_CUE_AGE
        try:
            on_event(event, at)
        except Exception:
            pass
        finally:
            REPLAY.quiet = False
    try:
        replaying.unlink()
    except OSError:
        pass
    return len(events)


def saved_after(work):
    """Run a change, then save the state; a failed save never breaks the request."""
    result = work()
    try:
        save_state()
    except Exception:
        pass
    return result


def withdraw_answered(sid, event, tool, digest, now):
    """The agent went on at the PC: its card leaves the tablet. Call with LOCK held."""
    if event in TOOL_RESULTS:
        removed = PROMPTS.withdraw(sid, tool, digest, now)
    elif event in DONE_EVENTS | END_EVENTS | USER_EVENTS:
        removed = PROMPTS.withdraw(sid, now=now)
    else:
        return
    if removed:
        CHANGED.notify_all()


def is_away(now):
    """After "Me voy" until the PC is unlocked. Call with LOCK held."""
    since = AWAY["since"]
    if since is None:
        return False
    if monitor.session_locked():
        AWAY["locked"] = True
        return True
    if AWAY["locked"] or now - since > AWAY_GRACE:
        AWAY["since"] = None
        return False
    return True


def someone_at_pc(now):
    return not is_away(now) and pc_actions.idle_seconds() < PRESENT_IDLE


NATIVE_TITLES = {}


def display_title(source, session, session_title, project=""):
    """The agent's name and the chat's title, reading the agent's store at most every 30 s."""
    agent = AGENT_NAMES.get(source) or source[:24]
    if session_title:
        return agent, session_title
    now = time.monotonic()
    cached = NATIVE_TITLES.get((source, session))
    if cached is None or now - cached[0] > 30:
        cached = (now, native_title(source, session))
        NATIVE_TITLES[(source, session)] = cached
    return agent, cached[1] or project


def ask(payload):
    """A hook's permission request or question. Returns {"id"} to poll, or {"skip"}."""
    source = str(payload.get("source") or "agent")
    tool_raw = str(payload.get("tool") or "")
    tool = tool_raw.lower().rsplit(".", 1)[-1]
    tool_input = payload.get("tool_input")
    if tool in QUIET_TOOLS:
        return {"skip": "housekeeping tool"}
    with LOCK:
        at_pc = source in WAIT_FOR_PC_SOURCES and (monitor.SHOWING.is_set() or someone_at_pc(time.time()))
    if at_pc:
        # The agent asks at the PC, unless it approves by itself: wait and see.
        timer = threading.Timer(LATE_ATTENTION, late_attention, ({**payload, "event": "PermissionRequest"}, time.time()))
        timer.daemon = True
        timer.start()
        return {"skip": "someone is at the PC"}
    on_event({**payload, "event": "PermissionRequest"})
    if monitor.SHOWING.is_set():
        # Only the sound: the agent asks at the PC.
        return {"skip": "the tablet is a monitor"}
    with LOCK:
        now = time.time()
        sid = session_key(payload)
        kind = "permission"
        questions = None
        if tool == "askuserquestion":
            questions = questions_of(tool_input)
            if questions is None:
                return {"skip": "question the tablet cannot show"}
            kind = "question"
        item = SESSIONS.get(sid) or {}
        agent, title = display_title(
            source, sid.partition(":")[2], item.get("session_title", ""), item.get("project", ""))
        timeout = number(payload.get("timeout")) or ASK_TIMEOUT
        prompt_id = PROMPTS.add(
            sid, source, kind, agent, title, tool,
            TOOL_NAMES.get(tool, tool_raw[:40]),
            tool_detail(tool, tool_input) if kind == "permission" else "",
            questions, input_hash(tool_input), now, min(timeout, ASK_TIMEOUT),
        )
        CHANGED.notify_all()
        return {"id": prompt_id}


def release_prompts():
    """The tablet became a monitor: what was waiting there goes back to the PC."""
    with LOCK:
        for prompt in PROMPTS.pending():
            PROMPTS.finish(prompt, "skipped", now=time.time())
        CHANGED.notify_all()


def watch_slow_prompt(payload):
    """Show as attention a tool call that may be waiting on its own dialog (see
    SLOW_PROMPT_WAIT), unless it returned in time."""
    if str(payload.get("event") or "").lower() != "pretooluse" or not payload.get("may_prompt"):
        return
    timer = threading.Timer(SLOW_PROMPT_WAIT, late_attention,
                            ({**payload, "event": "PermissionRequest"}, time.time()))
    timer.daemon = True
    timer.start()


def late_attention(payload, asked):
    """Show a request the agent took to its own window, if nothing happened since."""
    with LOCK:
        item = SESSIONS.get(session_key(payload))
        if item is not None and item["updated"] > asked:
            return
    on_event(payload)


def poll(prompt_id, wait=1.0):
    """What happened to a request, waiting up to `wait` seconds for news."""
    with CHANGED:
        deadline = time.time() + wait
        while True:
            now = time.time()
            expire_prompts(now)
            prompt = PROMPTS.items.get(prompt_id)
            if prompt is None:
                return {"status": "unknown"}
            prompt["polled"] = now
            if prompt["status"] != "pending" or now >= deadline:
                return {"status": prompt["status"], "answer": prompt["answer"]}
            CHANGED.wait(max(0.0, deadline - now))


def expire_prompts(now):
    """Call with LOCK held. A hook that stopped asking was ended at the PC: its chat
    does not come back as "te espera en la PC"."""
    ended = PROMPTS.expire(now)
    for prompt in ended:
        item = SESSIONS.get(prompt["sid"])
        if prompt["status"] == "abandoned" and item:
            ACKED[prompt["sid"]] = item["updated"]
    if ended:
        CHANGED.notify_all()


def resume_session(sid, now):
    """The tablet answered: the agent goes on. Call with LOCK held."""
    item = SESSIONS.get(sid)
    if not item or item["state"] != "attention":
        return
    if any(prompt["sid"] == sid for prompt in PROMPTS.pending()):
        return
    SESSIONS[sid] = {**item, "state": "work", "updated": now, "pending": None}


def answer(body):
    """The tablet answered a card. Returns an error message or None."""
    card_id = str(body.get("id") or "")
    action = str(body.get("action") or "")
    focus_sid = None
    with LOCK:
        now = time.time()
        if card_id.startswith("s:"):
            # A chat that waits at the PC: hide its card, maybe go there.
            sid = card_id[2:]
            item = SESSIONS.get(sid)
            if item is None:
                return "gone"
            ACKED[sid] = item["updated"]
            focus_sid = sid if action == "pc" else None
        else:
            expire_prompts(now)
            prompt = PROMPTS.items.get(card_id)
            if prompt is None or prompt["status"] != "pending":
                return "gone"
            if action in ("pc", "hide"):
                PROMPTS.finish(prompt, "skipped", now=now)
                item = SESSIONS.get(prompt["sid"])
                if item:
                    ACKED[prompt["sid"]] = item["updated"]
                focus_sid = prompt["sid"] if action == "pc" else None
            elif prompt["kind"] == "permission":
                decision = body.get("decision")
                if decision not in ("allow", "deny"):
                    return "bad decision"
                PROMPTS.finish(prompt, "answered", {"decision": decision}, now)
                resume_session(prompt["sid"], now)
            else:
                answers = question_answers(prompt, body.get("answers"))
                if answers is None:
                    return "bad answers"
                PROMPTS.finish(prompt, "answered", {"answers": answers}, now)
                resume_session(prompt["sid"], now)
            CHANGED.notify_all()
        origin = ORIGINS.get(focus_sid) if focus_sid else None
        hints = focus_hints(focus_sid) if focus_sid else []
        source = (SESSIONS.get(focus_sid) or {}).get("source", "") if focus_sid else ""
    if focus_sid:
        bring_chat(focus_sid, origin, hints, source)
    return None


def question_answers(prompt, raw):
    """{question: label} with only offered labels; several joined by commas."""
    if not isinstance(raw, dict):
        return None
    answers = {}
    for question in prompt["questions"]:
        picked = raw.get(question["question"])
        if isinstance(picked, str):
            picked = [picked]
        if not isinstance(picked, list) or not picked or len(picked) != len(set(picked)):
            return None
        if any(label not in question["options"] for label in picked):
            return None
        if len(picked) > 1 and not question["multi"]:
            return None
        ordered = [label for label in question["options"] if label in picked]
        answers[question["question"]] = ", ".join(ordered)
    return answers


def bring_chat(sid, origin, hints, source):
    """Show a chat at the PC: its link makes its desktop app open that very chat, then
    its window comes forward. True when either worked. Call without LOCK."""
    opened = chat_links.open_link(chat_links.link(source, sid.partition(":")[2], origin))
    if opened:
        # Let the app take the link before its window is raised.
        time.sleep(0.4)
    return pc_actions.focus_session(origin, hints, source) or opened


def focus_hints(sid):
    item = SESSIONS.get(sid) or {}
    return [item.get("session_title", ""), item.get("project", "")]


def shown_session():
    """The session Glitch is showing. Call with LOCK held."""
    batteries = current_batteries(time.time())
    helpers = helper_counts()
    # A command-line run is shown by the chat that launched it, or not at all.
    return max(
        (item for item in SESSIONS.values() if not item.get("headless")),
        key=lambda item: (
            STATE_PRIORITY.get(shown_state(item, helpers), 0),
            shown_state(item, helpers) == "work" and batteries.get(item["source"]) != "empty",
            item["updated"],
        ),
        default=None,
    )


CHAT_LIMIT = 8
CHAT_ORDER = {"attention": 0, "work": 1, "done": 2, "background": 2, "idle": 3}
# An agent that is not itself a launcher app still shows that app's icon.
CHAT_APPS = {"cursor-cli": "cursor"}


def chat_list():
    """The chats the "Chats…" menu shows: what is happening now or just finished, most
    urgent first, then the most recent. A chat at rest is left out. Each carries the id
    of the launcher app whose icon it shows, how long ago it last changed, and the
    command-line runs it launched that are still working. A run whose chat is unknown
    goes last, marked CLI. Call with LOCK held."""
    now = time.time()
    helpers = helper_counts()
    children = {}
    for item in SESSIONS.values():
        parent = launched_by(item) if item.get("headless") else ""
        if parent and item["state"] in ACTIVE_STATES:
            agent, title = display_title(
                item["source"], item["id"].partition(":")[2], item.get("session_title", ""), item.get("project", ""))
            children.setdefault(parent, []).append({
                "agent": agent,
                "title": title or item.get("project", "") or agent,
                "state": item["state"],
                "ago": int(now - item.get("started", item["updated"])),
            })
    chats = sorted(
        (item for item in SESSIONS.values()
         if not (item.get("headless") and launched_by(item)) and shown_state(item, helpers) != "idle"),
        key=lambda item: (bool(item.get("headless")), CHAT_ORDER.get(shown_state(item, helpers), 4),
                          -item["updated"]))
    result = []
    for item in chats[:CHAT_LIMIT]:
        source = item["source"]
        agent, title = display_title(
            source, item["id"].partition(":")[2], item.get("session_title", ""), item.get("project", ""))
        if item.get("headless"):
            agent = f"{agent} (CLI)"
        result.append({
            "id": item["id"],
            "agent": agent,
            "title": title or agent,
            "project": item.get("project", ""),
            "state": shown_state(item, helpers),
            "app": source if source in launcher.BY_ID else CHAT_APPS.get(source, ""),
            "ago": int(now - item["updated"]),
            "children": sorted(children.get(item["id"], []), key=lambda child: -child["ago"]),
        })
    return result

def action(body):
    """An action from the tablet's menu. Returns an error message or None."""
    name = body.get("action")
    if name == "focus":
        with LOCK:
            # A chat picked in "Chats…", or the one Glitch is showing.
            chat = body.get("chat")
            if chat is None:
                item = shown_session()
            else:
                item = SESSIONS.get(chat) if isinstance(chat, str) else None
            if item is not None and item.get("headless") and launched_by(item):
                item = SESSIONS[launched_by(item)]
            if item is None:
                return "no chat"
            origin = ORIGINS.get(item["id"])
            hints = focus_hints(item["id"])
            orphan = bool(item.get("headless"))
        if orphan:
            # No chat of its own to open: the nearest window among its processes.
            return None if pc_actions.focus_session(origin, hints, item["source"]) else "not focused"
        return None if bring_chat(item["id"], origin, hints, item["source"]) else "not focused"
    if name == "away":
        with LOCK:
            AWAY.update(since=time.time(), locked=False)
        pc_actions.lock()
        return None
    if name == "open":
        return launcher.open_app(str(body.get("app") or ""))
    if name == "close":
        return task_manager.close(str(body.get("app") or ""))
    return "unknown action"


def cards(now):
    """What the tablet must answer or know, oldest first. Call with LOCK held."""
    if monitor.SHOWING.is_set():
        return []
    result = []
    pending = PROMPTS.pending()
    asking = {prompt["sid"] for prompt in pending}
    for prompt in pending:
        result.append({
            "id": prompt["id"],
            "kind": prompt["kind"],
            "agent": prompt["agent"],
            "title": prompt["title"],
            "tool": prompt["label"],
            "detail": prompt["detail"],
            "questions": prompt["questions"],
            "at": prompt["created"],
        })
    for item in SESSIONS.values():
        if item["state"] != "attention" or item["id"] in asking or ACKED.get(item["id"]) == item["updated"]:
            continue
        agent, title = display_title(
            item["source"], item["id"].partition(":")[2], item["session_title"], item["project"])
        result.append({
            "id": "s:" + item["id"],
            "kind": "attention",
            "agent": agent,
            "title": title,
            "tool": "Te espera en la PC",
            "detail": "",
            "questions": [],
            "at": item["updated"],
        })
    result.sort(key=lambda card: card["at"])
    for card in result:
        card["title"] = clip(f"{card['agent']} · {card['title']}" if card["title"] else card["agent"], 90)
        del card["at"]
    return result


def close_cursor_turns(completed, idle=None, now=None):
    """Close Cursor sessions that its logs report as finished.

    completed: turn ids (hook generations) with a logged outcome.
    idle: conversation -> when its last logged turn ended. A session whose
    conversation has no turn running is closed once it has been quiet for
    CURSOR_IDLE_GRACE seconds, so a new turn has time to log its start.
    """
    idle = idle or {}
    with LOCK:
        now = time.time() if now is None else now
        for sid, item in SESSIONS.items():
            if item["source"] != "cursor" or item["state"] not in ACTIVE_STATES:
                continue
            if item["generation"] in completed:
                SESSIONS[sid] = {**item, "state": finished_state(item), "updated": now, "pending": None,
                                 "launched": left_running(item), "open_calls": {}}
                record_completion(SESSIONS[sid])
                continue
            close_if_idle(sid, item, idle, CURSOR_IDLE_GRACE, now)


def left_running(item):
    """What a session left running: launched in the background, or calls still open."""
    labels = list(item.get("launched") or []) + [
        entry["label"] for entry in (item.get("open_calls") or {}).values()]
    return labels[-BACKGROUND_KEEP:]


def finished_state(item):
    """How a working session's turn ended: with something left running or not."""
    return "background" if left_running(item) else "done"


def close_if_idle(sid, item, idle, grace, now):
    """Close a working session whose agent logged that its last turn ended.

    It must have been quiet for grace seconds, so a new turn has time to log its
    start. Call with LOCK held.
    """
    ended = idle.get(sid.partition(":")[2])
    if ended is None or item["state"] != "work" or now - item["updated"] < grace:
        return
    # A turn that ended after its last report finished normally; an older
    # outcome means the report came after the turn, so nothing was running.
    finished = ended >= item["updated"] - grace
    SESSIONS[sid] = {**item, "state": finished_state(item) if finished else "idle", "updated": now,
                     "pending": None, "launched": left_running(item) if finished else [], "open_calls": {}}
    if finished:
        record_completion(SESSIONS[sid])


def close_codex_turns(idle, gone=(), now=None):
    """Close Codex sessions that are over though no Stop hook said so.

    Run without a window, Codex exits without its closing hooks (see
    codex_completion). idle: thread -> when its rollout says the last turn ended.
    gone: sessions whose Codex process has exited, which covers a rollout whose last
    lines were never written.
    """
    with LOCK:
        now = time.time() if now is None else now
        for sid, item in list(SESSIONS.items()):
            if item["source"] != "codex" or item["state"] not in ACTIVE_STATES:
                continue
            if sid in gone:
                # Codex exited: nothing it left running can wake it again.
                SESSIONS[sid] = {**item, "state": "done", "updated": now, "pending": None, "launched": [],
                                 "open_calls": {}}
                record_completion(SESSIONS[sid])
            else:
                close_if_idle(sid, item, idle, CODEX_IDLE_GRACE, now)


# How far an interruption may precede the last hook (two clocks of one PC).
INTERRUPT_SLACK = 2.0


def close_claude_interrupts(interrupted, now=None):
    """Stop showing as working the Claude sessions whose turn the user interrupted.

    An interrupted turn sends no Stop hook. interrupted: session id -> when its
    transcript says the user interrupted it. An interruption older than the session's
    last hook belongs to an earlier turn. No sound: the user stopped it.
    """
    with LOCK:
        now = time.time() if now is None else now
        for sid, item in list(SESSIONS.items()):
            if item["source"] != "claude" or item["state"] not in ACTIVE_STATES:
                continue
            at = interrupted.get(sid.partition(":")[2])
            if at is None or at < item["updated"] - INTERRUPT_SLACK:
                continue
            SESSIONS[sid] = {**item, "state": "idle", "updated": now, "pending": None, "launched": [],
                             "open_calls": {}}


def claude_interrupt_loop():
    reader = ClaudeInterrupts()
    while True:
        with LOCK:
            active = {
                item["id"].partition(":")[2]
                for item in SESSIONS.values()
                if item["source"] == "claude" and item["state"] in ACTIVE_STATES
            }
        if active:
            try:
                close_claude_interrupts(reader.interrupted(active))
            except Exception:
                pass
        time.sleep(2)


# What the process an origin names as its agent may be: the agent itself, the editor
# its chats run in, or node running the agent's script. Anything else took its pid.
AGENT_PROCESS_EXES = pc_actions.AGENT_EXES | pc_actions.AGENT_APP_EXES | {"node.exe"}


def departed_agents(origins, table):
    """Sessions whose agent process has exited, for every agent but Codex (which has
    its own check, see codex_to_close).

    origins: sid -> what the hook reported. The nearest agent among the hook's
    ancestors is the session's own. An origin without one is over when every pid it
    recorded has exited. An empty table (no process list) proves nothing.
    """
    if not table:
        return set()
    gone = set()
    for sid, origin in origins.items():
        origin = origin or {}
        agents = [pid for pid in origin.get("agents") or [] if isinstance(pid, int)]
        if agents:
            exe = table.get(agents[0], (0, ""))[1].lower()
            if exe not in AGENT_PROCESS_EXES:
                gone.add(sid)
            continue
        pids = [pid for pid in origin.get("pids") or [] if isinstance(pid, int)]
        if pids and all(pid not in table for pid in pids):
            gone.add(sid)
    return gone


def close_departed_agents(gone, now=None):
    """Stop showing as working the sessions whose agent exited without a closing hook
    (its window closed, or killed mid-turn). No sound: nothing finished."""
    with LOCK:
        now = time.time() if now is None else now
        for sid in gone:
            item = SESSIONS.get(sid)
            if not item or item["source"] == "codex" or item["state"] not in ACTIVE_STATES:
                continue
            SESSIONS[sid] = {**item, "state": "idle", "updated": now, "pending": None, "launched": [],
                             "open_calls": {}}


def agent_exit_loop():
    while True:
        with LOCK:
            active = {
                item["id"]: ORIGINS.get(item["id"]) or {}
                for item in SESSIONS.values()
                if item["source"] != "codex" and item["state"] in ACTIVE_STATES
            }
        if active:
            try:
                close_departed_agents(departed_agents(active, pc_actions.processes()))
            except Exception:
                pass
        time.sleep(2)


def codex_agent_alive(origin, table):
    """True when the hook named Codex's own process and that process is still Codex."""
    pid = (origin or {}).get("agent")
    return isinstance(pid, int) and table.get(pid, (0, ""))[1].lower() in pc_actions.CODEX_EXES


def departed_codex(origins, table):
    """Sessions whose Codex process has exited.

    origins: sid -> what the hook reported. The agent pid is Codex itself. A run
    that never recorded it (none of the hook's parents was codex.exe) is over when
    every pid it did record has exited.
    """
    gone = set()
    for sid, origin in origins.items():
        origin = origin or {}
        pid = origin.get("agent")
        if isinstance(pid, int):
            if not codex_agent_alive(origin, table):
                gone.add(sid)
            continue
        pids = [item for item in origin.get("pids") or [] if isinstance(item, int)]
        if pids and all(item not in table for item in pids):
            gone.add(sid)
    return gone


def codex_to_close(origins, table, reader):
    """Working Codex sessions that are over: the process exited, or a run that never
    named its process stopped writing its rollout (killed before task_complete)."""
    gone = departed_codex(origins, table)
    quiet = [
        sid.partition(":")[2] for sid, origin in origins.items()
        if sid not in gone and not codex_agent_alive(origin, table)
    ]
    if quiet:
        stalled = reader.stalled(quiet)
        gone |= {sid for sid in origins if sid.partition(":")[2] in stalled}
    return gone


def codex_completion_loop():
    reader = CodexCompletions(Path.home() / ".codex" / "sessions")
    while True:
        with LOCK:
            active = {
                item["id"]: ORIGINS.get(item["id"]) or {}
                for item in SESSIONS.values()
                if item["source"] == "codex" and item["state"] in ACTIVE_STATES
            }
        if active:
            gone = codex_to_close(active, pc_actions.processes(), reader)
            close_codex_turns(reader.idle({sid.partition(":")[2] for sid in active}), gone)
        time.sleep(1)


def cursor_completion_loop():
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return
    cursor = Path(appdata) / "Cursor"
    reader = CursorCompletions(cursor / "logs", cursor / "molten" / "logs")
    while True:
        with LOCK:
            active = [
                item for item in SESSIONS.values()
                if item["source"] == "cursor" and item["state"] in ACTIVE_STATES
            ]
            generations = {item["generation"] for item in active if item["generation"]}
            conversations = {item["id"].partition(":")[2] for item in active}
        if active:
            completed = reader.completed(generations)
            close_cursor_turns(completed, reader.idle(conversations))
        time.sleep(1)


def log_event(payload):
    """Keep a trail of what each hook reported and what Glitch made of it."""
    sid = session_key(payload)
    with LOCK:
        state = (SESSIONS.get(sid) or {}).get("state", "ended" if sid in ENDED_SESSIONS else "-")
    line = json.dumps({
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": payload.get("source"),
        "event": payload.get("event"),
        "session": payload.get("session"),
        "parent": payload.get("parent") or None,
        "generation": payload.get("generation") or None,
        "tool": payload.get("tool") or None,
        "background": payload.get("background") or None,
        "running": payload.get("running") or None,
        "finished": payload.get("finished") or None,
        "state": state,
    }, ensure_ascii=False)
    write_log(line)


def write_log(line):
    try:
        if EVENT_LOG.exists() and EVENT_LOG.stat().st_size > EVENT_LOG_LIMIT:
            EVENT_LOG.replace(EVENT_LOG.with_suffix(".log.1"))
        with EVENT_LOG.open("a", encoding="utf-8") as log:
            log.write(line + "\n")
    except OSError:
        pass


def view(private=False):
    """The tablet's picture. Only a tablet with the key sees the cards: they show
    commands and paths."""
    with LOCK:
        now = time.time()
        expire_done(now)
        expire_prompts(now)
        item = shown_session()
        result = {"cue_stream": CUE_STREAM, "cues": list(CUES)}
        if private:
            result["cards"] = cards(now)
            result["away"] = is_away(now)
            result["apps"] = launcher.listing()
            result["chats"] = chat_list()
        if item is None:
            # No chat to follow: the quota read last, so the battery is still useful.
            fresh = fresh_quotas(now)
            main = max(fresh, key=lambda source: BATTERY[source][0], default="")
            return {
                **result,
                "state": "idle",
                **quota_panel(main, now),
                "title": LABELS["idle"][0],
                "detail": "Ningún agente está trabajando.",
            }
        state = shown_state(item, helper_counts())
        name, detail = LABELS[state]
        if item["state"] == "background" and item.get("launched"):
            detail = "Dejó corriendo: " + ", ".join(item["launched"])
        return {
            **result,
            "state": state,
            **quota_panel(item["source"], now),
            "title": f"{name} · {item['title']}",
            "detail": detail,
        }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _send(self, code, body, content_type):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, value):
        self._send(code, json.dumps(value, ensure_ascii=False), "application/json; charset=utf-8")

    def _local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _keyed(self):
        given = self.headers.get("X-Glitch-Key") or ""
        return bool(given) and hmac.compare_digest(given.encode("utf-8"), tablet_key().encode("utf-8"))

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 262144:
            raise ValueError("too large")
        raw = self.rfile.read(length) if length else b""
        payload = json.loads(raw.decode("utf-8")) if raw else {}
        if not isinstance(payload, dict):
            raise ValueError("object required")
        return payload

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/state":
            self._json(200, view(private=self._keyed()))
            return
        if path.startswith("/icon/") and self._keyed():
            data = launcher.icon(path[len("/icon/"):])
            if data is None:
                self._send(404, "no icon", "text/plain; charset=utf-8")
            else:
                self._send(200, data, "image/png")
            return
        if path == "/apps" and self._keyed():
            self._json(200, {"apps": task_manager.listing()})
            return
        if path.startswith("/app-icon/") and self._keyed():
            data = task_manager.icon(path[len("/app-icon/"):])
            if data is None:
                self._send(404, "no icon", "text/plain; charset=utf-8")
            else:
                self._send(200, data, "image/png")
            return
        if path.startswith("/ask/") and self._local():
            wait = 1.0 if "wait" in self.path else 0.0
            self._json(200, poll(path[len("/ask/"):], wait))
            return
        if path in ("/", "/index.html", "/glitch.html"):
            if not HTML.exists():
                self._send(404, "missing glitch.html", "text/plain; charset=utf-8")
                return
            self._send(200, HTML.read_bytes(), "text/html; charset=utf-8")
            return
        self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/ask" and self._local():
            try:
                self._json(200, ask(self._body()))
            except Exception:
                self._send(400, "bad request", "text/plain; charset=utf-8")
            return
        if path in ("/answer", "/action"):
            if not self._keyed():
                self._send(403, "forbidden", "text/plain; charset=utf-8")
                return
            try:
                body = self._body()
            except Exception:
                self._send(400, "bad request", "text/plain; charset=utf-8")
                return
            error = saved_after(lambda: answer(body) if path == "/answer" else action(body))
            # What was decided, never the answers' text.
            write_log(json.dumps({
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "tablet": path[1:],
                "id": body.get("id"),
                "action": body.get("action") or body.get("decision") or ("answers" if body.get("answers") else None),
                "app": body.get("app"),
                "error": error,
            }, ensure_ascii=False))
            self._json(409 if error else 200, {"error": error} if error else {})
            return
        if path != "/event":
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        try:
            payload = self._body()
            saved_after(lambda: on_event(payload))
            watch_slow_prompt(payload)
        except Exception:
            self._send(400, "bad request", "text/plain; charset=utf-8")
            return
        try:
            if payload.get("event") not in (None, "", "quota"):
                log_event(payload)
        except Exception:
            pass
        self._send(200, b"{}", "application/json")


class CableHandler(Handler):
    """The tablet through the USB cable. It arrives from 127.0.0.1, but it is not this PC: it
    gets nothing without the key, and never what is only for the hooks.

    Every answer goes in the sizes that do not hang adb (see monitor.PIECE)."""
    disable_nagle_algorithm = True

    def _local(self):
        return False

    def _send(self, code, body, content_type):
        wire, self.wfile = self.wfile, io.BytesIO()
        try:
            super()._send(code, body, content_type)
            data = self.wfile.getvalue()
        finally:
            self.wfile = wire
        head, end, rest = data.partition(b"\r\n\r\n")
        head += b"\r\nX-Pad: "
        extra = monitor.padding(len(head) + len(end) + len(rest))
        data = head + b"0" * extra + end + rest
        if len(data) > monitor.WINDOW:
            # It would need the tablet to say what it received. It asks again through Wi-Fi.
            self._send(503, "too large for the cable", "text/plain; charset=utf-8")
            return
        for at in range(0, len(data), monitor.PIECE):
            wire.write(data[at:at + monitor.PIECE])

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self._send(code, message or "error", "text/plain; charset=utf-8")

    def do_GET(self):
        if self._keyed():
            super().do_GET()
        else:
            self._send(403, "forbidden", "text/plain; charset=utf-8")

    def do_POST(self):
        if self._keyed() and self.path in ("/answer", "/action"):
            super().do_POST()
        else:
            # What it sent is still unread.
            self.close_connection = True
            self._send(403, "forbidden", "text/plain; charset=utf-8")


def listen_cable():
    """The ports to open in the cable's tunnel: without this one, the tablet stays on Wi-Fi."""
    try:
        server = ThreadingHTTPServer(("127.0.0.1", CABLE_PORT), CableHandler)
    except OSError as exc:
        say(f"glitch cable not bound: {exc}")
        return ()
    threading.Thread(target=server.serve_forever, name="cable-server", daemon=True).start()
    return (CABLE_PORT,)


_KEY = []


def tablet_key():
    """The shared secret the tablet sends to see cards and answer them (.glitch-key)."""
    if not _KEY:
        try:
            key = KEY_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
        if len(key) < 16:
            key = secrets.token_urlsafe(24)
            KEY_FILE.write_text(key + "\n", encoding="utf-8")
        _KEY.append(key)
    return _KEY[0]


def say(message):
    stream = sys.stdout
    if stream is None:
        return
    try:
        print(message, flush=True)
    except OSError:
        pass


def discovery_loop():
    """The tablet broadcasts here so a new PC address does not need a reinstall."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", DISCOVERY_PORT))
    except OSError as exc:
        say(f"glitch discovery not bound: {exc}")
        return
    say(f"glitch discovery on 0.0.0.0:{DISCOVERY_PORT}")
    while True:
        try:
            data, addr = sock.recvfrom(64)
        except OSError:
            continue
        if data.strip() == b"glitch?":
            sock.sendto(b"glitch", addr)


def restore():
    """Pick up where the last run left off, then the events missed while it was down.
    Once more a moment later, for a hook that wrote while this one was starting."""
    since = load_state()
    drain_pending(since)
    saved_after(lambda: None)

    def again():
        if drain_pending(since):
            saved_after(lambda: None)

    threading.Timer(3.0, again).start()


def main():
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError:
        return 0
    tablet_key()
    restore()
    launcher.warm()
    threading.Thread(target=discovery_loop, name="discovery", daemon=True).start()
    threading.Thread(target=cursor_completion_loop, name="cursor-completion", daemon=True).start()
    threading.Thread(target=codex_completion_loop, name="codex-completion", daemon=True).start()
    threading.Thread(target=claude_interrupt_loop, name="claude-interrupts", daemon=True).start()
    threading.Thread(target=agent_exit_loop, name="agent-exit", daemon=True).start()
    threading.Thread(target=copilot_quota_loop, name="copilot-quota", daemon=True).start()
    monitor.start(tablet_key(), release_prompts, listen_cable())
    say(f"glitch listening on 0.0.0.0:{PORT}")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
