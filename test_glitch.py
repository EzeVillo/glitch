import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import ask as ask_hook
import chat_links
import claude_interrupts
import icons
import launcher
import pc_actions
import report
import server
import task_manager
from codex_completion import STALL, CodexCompletions
from copilot_quota import copilot_window
from cursor_completion import CursorCompletions
from quota import codex_quota


def transcript_line(kind, text=None, at="2026-12-08T04:38:48.457Z", sidechain=False, blocks=None):
    content = blocks if blocks is not None else [{"type": "text", "text": text}]
    return json.dumps({"type": kind, "isSidechain": sidechain, "timestamp": at,
                       "message": {"role": kind, "content": content}})


class ClaudeInterruptTests(unittest.TestCase):
    def setUp(self):
        server.SESSIONS.clear()
        server.CUES.clear()

    def test_last_message_interrupted_gives_its_time(self):
        lines = [transcript_line("assistant", "trabajando"),
                 transcript_line("user", "[Request interrupted by user for tool use]"),
                 '{"type": "api-request-blob"}', "{partial"]
        at = claude_interrupts.interrupted_at(lines)
        self.assertAlmostEqual(at, datetime(2026, 12, 8, 4, 38, 48, 457000, timezone.utc).timestamp())
        self.assertIsNotNone(claude_interrupts.interrupted_at([transcript_line("user", "[Request interrupted by user]")]))

    def test_anything_said_after_the_interruption_clears_it(self):
        interrupted = transcript_line("user", "[Request interrupted by user]")
        self.assertIsNone(claude_interrupts.interrupted_at([interrupted, transcript_line("user", "seguí")]))
        self.assertIsNone(claude_interrupts.interrupted_at([interrupted, transcript_line("assistant", "ok")]))
        tool_result = transcript_line("user", blocks=[{"type": "tool_result", "content": "x"}])
        self.assertIsNone(claude_interrupts.interrupted_at([interrupted, tool_result]))
        # A subagent's messages are not the chat's.
        self.assertIsNotNone(claude_interrupts.interrupted_at(
            [interrupted, transcript_line("assistant", "sub", sidechain=True)]))

    def test_reader_finds_the_transcript_and_rereads_only_changes(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "C--proyecto", "abc.jsonl")
            path.parent.mkdir()
            path.write_text(transcript_line("user", "[Request interrupted by user]") + "\n", encoding="utf-8")
            reader = claude_interrupts.ClaudeInterrupts(root)
            self.assertEqual(list(reader.interrupted({"abc", "otra"})), ["abc"])
            with patch.object(claude_interrupts, "interrupted_at") as parse:
                reader.interrupted({"abc"})
            parse.assert_not_called()
            with open(path, "a", encoding="utf-8") as out:
                out.write(transcript_line("user", "de nuevo") + "\n")
            self.assertEqual(reader.interrupted({"abc"}), {})

    def test_interrupted_turn_goes_idle_without_sound(self):
        server.on_event({"source": "claude", "session": "s", "event": "UserPromptSubmit"}, at=1000.0)
        server.on_event({"source": "claude", "session": "s", "event": "PreToolUse", "tool": "Bash"}, at=1010.0)
        # An interruption from an earlier turn changes nothing.
        server.close_claude_interrupts({"s": 900.0}, now=1020.0)
        self.assertEqual(server.SESSIONS["claude:s"]["state"], "work")
        server.close_claude_interrupts({"s": 1012.0}, now=1020.0)
        self.assertEqual(server.SESSIONS["claude:s"]["state"], "idle")
        self.assertEqual([cue["type"] for cue in server.view()["cues"]], [])
        # Another agent's session is left alone.
        server.on_event({"source": "cursor-cli", "session": "s", "event": "UserPromptSubmit"}, at=1000.0)
        server.close_claude_interrupts({"s": 1012.0}, now=1020.0)
        self.assertEqual(server.SESSIONS["cursor-cli:s"]["state"], "work")


class AgentExitTests(unittest.TestCase):
    def setUp(self):
        server.SESSIONS.clear()
        server.CUES.clear()
        server.ORIGINS.clear()

    def test_session_whose_agent_exited_goes_idle_without_sound(self):
        # A prompt cancelled at once, then the console closed: no Stop, no interruption.
        origin = {"pids": [30, 8, 2], "console": 0, "agents": [8, 2]}
        server.on_event({"source": "claude", "session": "s", "event": "UserPromptSubmit", "origin": origin})
        sid = "claude:s"
        alive = {8: (2, "claude.exe"), 2: (1, "claude.exe")}
        self.assertEqual(server.departed_agents({sid: server.ORIGINS[sid]}, alive), set())
        # Its own agent is gone though the app that hosted it lives on.
        gone = server.departed_agents({sid: server.ORIGINS[sid]}, {2: (1, "claude.exe")})
        self.assertEqual(gone, {sid})
        server.close_departed_agents(gone)
        self.assertEqual(server.SESSIONS[sid]["state"], "idle")
        self.assertEqual([cue["type"] for cue in server.view()["cues"]], [])

    def test_reused_pid_is_not_the_agent(self):
        origins = {"copilot:s": {"agents": [8]}}
        self.assertEqual(server.departed_agents(origins, {8: (1, "notepad.exe"), 9: (1, "x")}), {"copilot:s"})
        self.assertEqual(server.departed_agents(origins, {8: (1, "node.exe")}), set())

    def test_origin_without_agents_is_gone_when_all_its_pids_are(self):
        origins = {"cursor-cli:s": {"pids": [10, 20]}}
        self.assertEqual(server.departed_agents(origins, {20: (1, "WindowsTerminal.exe")}), set())
        self.assertEqual(server.departed_agents(origins, {99: (1, "x")}), {"cursor-cli:s"})
        # Nothing recorded, or no process list: nothing is known to be gone.
        self.assertEqual(server.departed_agents({"claude:s": {}}, {99: (1, "x")}), set())
        self.assertEqual(server.departed_agents(origins, {}), set())

    def test_only_working_sessions_of_other_agents_close(self):
        server.on_event({"source": "codex", "session": "c", "event": "UserPromptSubmit"})
        server.on_event({"source": "claude", "session": "d", "event": "UserPromptSubmit"})
        server.on_event({"source": "claude", "session": "d", "event": "Stop"})
        server.close_departed_agents({"codex:c", "claude:d", "claude:unknown"})
        self.assertEqual(server.SESSIONS["codex:c"]["state"], "work")
        self.assertEqual(server.SESSIONS["claude:d"]["state"], "done")


class AgentPidsTests(unittest.TestCase):
    def test_editors_count_as_agents(self):
        # A chat inside Cursor or VS Code runs in the editor's own process.
        table = {5: (4, "agent.exe"), 4: (3, "powershell.exe"), 3: (1, "Cursor.exe"), 2: (1, "Code.exe")}
        self.assertEqual(pc_actions.agent_pids([5, 4, 3], table, reader=lambda pid: []), [5, 3])
        self.assertEqual(pc_actions.agent_pids([2], table, reader=lambda pid: []), [2])


class HeadlessDetectionTests(unittest.TestCase):
    def test_print_flags_mark_one_shot_runs(self):
        self.assertTrue(pc_actions.is_headless(["claude.exe", "-p", "hola"]))
        self.assertTrue(pc_actions.is_headless(["agent.exe", "--print", "hola"]))
        self.assertTrue(pc_actions.is_headless(["copilot.exe", "--prompt", "hola"]))
        self.assertTrue(pc_actions.is_headless(["agent.exe", "--prompt-file", "brief.md", "--cwd", "x"]))
        self.assertTrue(pc_actions.is_headless(["C:/x/codex.exe", "exec", "hola"]))
        self.assertTrue(pc_actions.is_headless(["node.exe", "C:/npm/codex.js", "e", "hola"]))

    def test_chats_are_not_headless(self):
        self.assertFalse(pc_actions.is_headless(["claude.exe", "--output-format", "stream-json"]))
        self.assertFalse(pc_actions.is_headless(["codex.exe", "app-server"]))
        self.assertFalse(pc_actions.is_headless(["agent.exe", "exec"]))
        self.assertFalse(pc_actions.is_headless(["codex.exe", "explica exec"]))

    def test_nearest_agent_ancestor_decides(self):
        table = {1: (2, "bash.exe"), 2: (3, "claude.exe"), 3: (4, "codex.exe")}
        args = {2: ["claude.exe", "-p", "x"], 3: ["codex.exe"]}
        self.assertEqual(pc_actions.agent_args([1, 2, 3], table, args.get), ["claude.exe", "-p", "x"])
        node = {5: (0, "node.exe")}
        self.assertEqual(pc_actions.agent_args([5], node, lambda pid: ["node.exe", "x/copilot/index.js", "-p"]),
                         ["node.exe", "x/copilot/index.js", "-p"])
        self.assertEqual(pc_actions.agent_args([5], node, lambda pid: ["node.exe", "server.js"]), [])

    def test_permission_of_a_headless_run_skips_the_tablet(self):
        stdin = type("In", (), {"buffer": __import__("io").BytesIO(b'{"tool_name": "Bash"}')})()
        with patch.object(pc_actions, "headless_run", return_value=True),                 patch.object(ask_hook, "call") as call,                 patch("sys.argv", ["ask.py", "claude"]), patch("sys.stdin", stdin):
            self.assertEqual(ask_hook.main(), 0)
        call.assert_not_called()

    def test_launcher_hints_come_from_each_agents_session_variable(self):
        env = {"CLAUDE_CODE_SESSION_ID": "a", "GROK_SESSION_ID": "b", "COPILOT_AGENT_SESSION_ID": "",
               "CODEX_THREAD_ID": "c"}
        self.assertEqual(pc_actions.launcher_hints(env), ["claude:a", "codex:c", "cursor-cli:b"])

    def test_sdk_entrypoint_is_headless(self):
        self.assertTrue(pc_actions.headless_run({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}))

    # As `claude remote-control --name Villotty` launched them on 2026-12-11.
    REMOTE_SESSION = ["C:/Users/x/.local/bin/claude.exe", "--print", "--sdk-url",
                      "https://api.anthropic.com/v1/code/sessions/cse_1", "--session-id", "cse_1",
                      "--input-format", "stream-json", "--output-format", "stream-json"]
    REMOTE_SERVER = ["C:/Users/x/.local/bin/claude.exe", "remote-control", "--name", "Villotty"]

    def test_remote_control_session_is_a_followed_chat(self):
        chain = [self.REMOTE_SESSION, self.REMOTE_SERVER]
        self.assertEqual(pc_actions.run_kind({}, chain), "remote")
        self.assertFalse(pc_actions.headless_run({}, chain))
        # Whatever entrypoint it says, and even if the server is not among its ancestors.
        self.assertEqual(pc_actions.run_kind({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, chain), "remote")
        self.assertEqual(pc_actions.run_kind({}, [self.REMOTE_SESSION]), "remote")
        no_url = ["claude.exe", "--print", "--session-id", "cse_1"]
        self.assertEqual(pc_actions.run_kind({}, [no_url, self.REMOTE_SERVER]), "remote")

    def test_one_shot_runs_are_still_headless(self):
        self.assertEqual(pc_actions.run_kind({}, [["claude.exe", "-p", "hola"], ["claude.exe"]]), "headless")
        self.assertEqual(pc_actions.run_kind({}, [["claude.exe", "--print", "x"], ["agent.exe", "-p", "y"]]),
                         "headless")
        self.assertEqual(pc_actions.run_kind({}, [["claude.exe", "--output-format", "stream-json"]]), "")
        self.assertEqual(pc_actions.run_kind({}, []), "")

    def test_agent_chain_reads_the_agent_and_its_launcher(self):
        table = {1: (2, "bash.exe"), 2: (3, "claude.exe"), 3: (4, "powershell.exe"), 4: (5, "claude.exe"),
                 5: (0, "claude.exe")}
        args = {2: self.REMOTE_SESSION, 4: self.REMOTE_SERVER, 5: ["Claude.exe"]}
        self.assertEqual(pc_actions.agent_chain([1, 2, 3, 4, 5], table, args.get),
                         [self.REMOTE_SESSION, self.REMOTE_SERVER])


class CursorCompletionTests(unittest.TestCase):
    def setUp(self):
        server.SESSIONS.clear()
        server.ENDED_SESSIONS.clear()
        server.BATTERY.clear()
        server.CUES.clear()

    def event(self, name, session="chat", generation="turn-1", source="cursor", **details):
        server.on_event({
            "source": source,
            "session": session,
            "generation": generation,
            "event": name,
            **details,
        })

    def cue_types(self):
        return [cue["type"] for cue in server.view()["cues"]]

    def test_completion_sounds_while_an_older_chat_is_working(self):
        self.event("beforeSubmitPrompt", title="Primer chat")
        self.event("beforeSubmitPrompt", session="other", generation="turn-2")
        self.event("afterAgentResponse", session="other", generation="turn-2")
        self.event("stop", session="other", generation="turn-2")

        self.assertEqual(server.view()["title"], "Trabajando · Primer chat")
        self.assertEqual(self.cue_types(), ["done"])
        server.close_cursor_turns({"turn-1"})
        server.close_cursor_turns({"turn-1"})
        self.assertEqual(server.view()["state"], "done")
        self.assertEqual(self.cue_types(), ["done", "done"])

    def test_turn_that_failed_stops_working_without_sound(self):
        # Claude Code sends StopFailure, not Stop, when a turn ends on an API error.
        self.event("UserPromptSubmit", session="cli", generation="", source="claude")
        self.event("StopFailure", session="cli", generation="", source="claude")

        self.assertEqual(server.SESSIONS["claude:cli"]["state"], "idle")
        self.assertEqual(server.view()["state"], "idle")
        self.assertEqual(self.cue_types(), [])

    def test_failed_turn_does_not_hide_a_finished_result(self):
        self.event("UserPromptSubmit", session="cli", generation="", source="claude")
        self.event("Stop", session="cli", generation="", source="claude")
        self.event("StopFailure", session="cli", generation="", source="claude")

        self.assertEqual(server.SESSIONS["claude:cli"]["state"], "done")

    def test_headless_run_finishes_without_sound(self):
        self.event("UserPromptSubmit", session="cli", generation="", source="claude", headless=True)
        self.event("PreToolUse", session="cli", generation="", source="claude")
        self.event("Stop", session="cli", generation="", source="claude")

        self.assertEqual(server.SESSIONS["claude:cli"]["state"], "done")
        self.assertEqual(self.cue_types(), [])

    def test_remote_control_session_sounds_and_shows(self):
        self.event("UserPromptSubmit", session="rc", generation="", source="claude", remote_control=True)
        self.event("PreToolUse", session="rc", generation="", source="claude")
        self.event("Stop", session="rc", generation="", source="claude", remote_control=True)

        self.assertFalse(server.SESSIONS["claude:rc"]["headless"])
        self.assertEqual(self.cue_types(), ["done"])

    def test_remote_control_clears_an_earlier_headless_mark(self):
        # Sessions saved before the fix were marked orchestrated by their --print.
        self.event("UserPromptSubmit", session="rc", generation="", source="claude", headless=True)
        self.event("Stop", session="rc", generation="", source="claude", headless=True)
        self.assertEqual(self.cue_types(), [])
        self.event("UserPromptSubmit", session="rc", generation="", source="claude", remote_control=True)
        self.event("PreToolUse", session="rc", generation="", source="claude")
        self.event("Stop", session="rc", generation="", source="claude", remote_control=True)

        self.assertFalse(server.SESSIONS["claude:rc"]["headless"])
        self.assertEqual(server.SESSIONS["claude:rc"]["launcher"], "")
        self.assertEqual(self.cue_types(), ["done"])

    def test_remote_control_is_never_attached_to_a_launching_chat(self):
        self.event("UserPromptSubmit", session="main", generation="", source="claude")
        self.event("UserPromptSubmit", session="rc", generation="", source="claude", remote_control=True,
                   launchers=["claude:main"])
        self.assertEqual(server.SESSIONS["claude:rc"]["launcher"], "")
        self.assertFalse(server.SESSIONS["claude:rc"]["headless"])

    def test_headless_session_ends_without_sound(self):
        self.event("UserPromptSubmit", session="cli", generation="", source="codex", headless=True)
        self.event("SessionEnd", session="cli", generation="", source="codex")

        self.assertEqual(self.cue_types(), [])

    def test_new_session_does_not_hide_a_finished_task(self):
        self.event("UserPromptSubmit", session="a", generation="", source="claude")
        self.event("Stop", session="a", generation="", source="claude")
        self.event("SessionStart", session="b", generation="", source="claude")
        self.assertEqual(server.view()["state"], "done")
        self.event("UserPromptSubmit", session="b", generation="", source="claude")
        self.assertEqual(server.view()["state"], "work")

    def test_finished_task_goes_back_to_idle_after_timeout(self):
        with patch.object(server.time, "time", return_value=1000):
            self.event("UserPromptSubmit", session="a", generation="", source="claude")
            self.event("Stop", session="a", generation="", source="claude")
        with patch.object(server.time, "time", return_value=1000 + server.DONE_TIMEOUT - 1):
            self.assertEqual(server.view()["state"], "done")
        with patch.object(server.time, "time", return_value=1000 + server.DONE_TIMEOUT):
            self.assertEqual(server.view()["state"], "idle")
            self.assertEqual(self.cue_types(), ["done"])
            self.event("UserPromptSubmit", session="a", generation="", source="claude")
            self.assertEqual(server.view()["state"], "work")

    def test_session_start_of_a_known_session_keeps_its_state(self):
        self.event("UserPromptSubmit", session="a", generation="", source="claude")
        self.event("Stop", session="a", generation="", source="claude")
        self.event("SessionStart", session="a", generation="", source="claude")
        self.assertEqual(server.view()["state"], "done")
        self.event("UserPromptSubmit", session="b", generation="", source="claude")
        self.event("SessionStart", session="b", generation="", source="claude")
        self.assertEqual(server.SESSIONS["claude:b"]["state"], "work")

    def test_stray_subagent_stop_does_not_start_work(self):
        self.event("UserPromptSubmit", session="a", generation="", source="claude")
        self.event("Stop", session="a", generation="", source="claude")
        self.event("SubagentStop", session="old", generation="", source="claude")
        self.assertNotIn("claude:old", server.SESSIONS)
        self.assertEqual(server.view()["state"], "done")
        self.event("SessionStart", session="new", generation="", source="claude")
        self.event("SubagentStop", session="new", generation="", source="claude")
        self.assertEqual(server.SESSIONS["claude:new"]["state"], "idle")

    def test_completion_label_names_the_finished_session(self):
        self.event("beforeSubmitPrompt", session_title="Chat que sigue activo")
        self.event("UserPromptSubmit", session="other", source="claude",
                   session_title="Ajustar sonido\ny estados", project="glitch")
        self.event("Stop", session="other", source="claude")
        self.event("SessionEnd", session="other", source="claude")

        self.assertEqual(server.view()["state"], "work")
        self.assertEqual([cue["label"] for cue in server.view()["cues"]],
                         ["Claude Code - Ajustar sonido y estados"])

    def test_title_lookup_also_runs_for_cursor_completion_from_logs(self):
        self.event("beforeSubmitPrompt", project="glitch")
        with patch.object(server, "native_title", return_value="Título en Cursor") as lookup:
            server.close_cursor_turns({"turn-1"})
        lookup.assert_called_once_with("cursor", "chat")
        self.assertEqual(server.view()["cues"][0]["label"], "Cursor - Título en Cursor")

    def test_closing_an_active_unnamed_session_labels_its_project(self):
        self.event("UserPromptSubmit", source="codex", project="glitch")
        self.event("SessionEnd", source="codex")
        self.event("SessionEnd", source="codex")
        self.event("Stop", source="codex")

        self.assertEqual(server.view()["state"], "idle")
        self.assertEqual([cue["label"] for cue in server.view()["cues"]], ["Codex - glitch"])

        self.event("UserPromptSubmit", source="codex", session_title="Chat retomado")
        self.event("Stop", source="codex")
        self.assertEqual(server.view()["cues"][-1]["label"], "Codex - Chat retomado")

    def test_each_pending_request_sounds_and_keeps_priority(self):
        self.event("beforeSubmitPrompt")
        self.event("PreToolUse", session="claude-chat", source="claude",
                   tool="AskUserQuestion", tool_call="question-1")
        self.event("PermissionRequest", session="claude-chat", source="claude",
                   tool="AskUserQuestion", tool_call="question-1")
        self.event("postToolUse", session="claude-chat", source="claude",
                   tool="Read", tool_call="background-read")
        self.event("postToolUse")
        self.assertEqual(server.view()["state"], "attention")
        self.assertEqual(self.cue_types(), ["attention"])

        self.event("PermissionRequest", tool="Shell", tool_call="approval-1")
        self.assertEqual(self.cue_types(), ["attention", "attention"])
        self.event("postToolUse", tool="Shell", tool_call="approval-1")
        self.assertEqual(server.view()["state"], "attention")

        self.event("PostToolUse", session="claude-chat", source="claude",
                   tool="AskUserQuestion", tool_call="question-1")
        self.assertEqual(server.view()["state"], "work")
        self.assertEqual(self.cue_types(), ["attention", "attention"])

    def test_empty_quota_does_not_hide_work_from_another_provider(self):
        self.event("UserPromptSubmit", source="codex", title="Codex", battery_used=92)
        self.event("UserPromptSubmit", source="claude", title="Claude Code", battery_used=100)
        self.assertEqual(server.view()["title"], "Trabajando · Codex")
        self.assertEqual(server.view()["battery"], "critical")

        self.event("PermissionRequest", source="claude", title="Claude Code")
        self.assertEqual(server.view()["title"], "Requiere tu atención · Claude Code")
        self.assertEqual(server.view()["battery"], "empty")
        self.event("PostToolUse", source="claude", title="Claude Code")
        self.assertEqual(server.view()["title"], "Trabajando · Codex")

    def test_missing_and_expired_quota_are_unknown(self):
        self.event("UserPromptSubmit", source="claude")
        self.assertEqual(server.view()["battery"], "unknown")

        with patch.object(server.time, "time", return_value=10):
            self.event("quota", source="claude", battery_windows=[
                {"used_percentage": 100, "resets_at": 20},
                {"used_percentage": 97, "resets_at": 30},
            ])
            self.assertEqual(server.view()["battery"], "empty")

        with patch.object(server.time, "time", return_value=20):
            self.assertEqual((server.view()["state"], server.view()["battery"]), ("work", "critical"))
        with patch.object(server.time, "time", return_value=30):
            self.assertEqual(server.view()["battery"], "unknown")

    def test_older_quota_from_another_session_does_not_overwrite_a_newer_reading(self):
        with patch.object(server.time, "time", return_value=200):
            self.event("UserPromptSubmit", source="codex")
            for observed, used in ((150, 0), (125, 98)):
                self.event("quota", source="codex", battery_observed_at=observed, battery_windows=[
                    {"used_percentage": used},
                ])
            self.assertEqual(server.view()["battery"], "normal")

    def test_quota_not_read_again_in_five_minutes_is_unknown(self):
        with patch.object(server.time, "time", return_value=1000):
            self.event("UserPromptSubmit", source="claude")
            self.event("quota", source="claude", battery_windows=[
                {"used_percentage": 40, "window_seconds": 5 * 3600},
            ])
        with patch.object(server.time, "time", return_value=1000 + server.QUOTA_FRESH):
            self.assertEqual(server.view()["battery"], "normal")
        with patch.object(server.time, "time", return_value=1001 + server.QUOTA_FRESH):
            view = server.view()
            self.assertEqual((view["battery"], view["windows"]), ("unknown", []))
            # Still says whose battery it is.
            self.assertEqual((view["quota_app"], view["quota_agent"]), ("claude", "Claude Code"))

    def test_battery_says_whose_it_is_and_lists_the_other_agents(self):
        with patch.object(server.time, "time", return_value=1000):
            self.event("quota", source="codex", battery_windows=[
                {"used_percentage": 84, "window_seconds": 5 * 3600},
            ])
        with patch.object(server.time, "time", return_value=1010):
            self.event("quota", source="copilot", battery_windows=[{"used_percentage": 3}])
        with patch.object(server.time, "time", return_value=1020):
            self.event("UserPromptSubmit", source="claude")
            self.event("quota", source="claude", battery_windows=[
                {"used_percentage": 12, "window_seconds": 5 * 3600},
            ])
            view = server.view()
            self.assertEqual((view["quota_app"], view["windows"]), ("claude", [{"used": 12, "label": "5h"}]))
            self.assertEqual([(item["app"], item["battery"], item["windows"]) for item in view["quotas"]], [
                ("copilot", "normal", [{"used": 3, "label": "gasto"}]),
                ("codex", "low", [{"used": 84, "label": "5h"}]),
            ])
        # An agent whose quota went stale leaves the list.
        with patch.object(server.time, "time", return_value=1005 + server.QUOTA_FRESH):
            self.assertEqual([item["app"] for item in server.view()["quotas"]], ["copilot"])

    def test_idle_shows_the_quota_read_last(self):
        with patch.object(server.time, "time", return_value=1000):
            self.event("quota", source="codex", battery_windows=[{"used_percentage": 20}])
            self.event("quota", source="claude", battery_windows=[{"used_percentage": 30}])
        with patch.object(server.time, "time", return_value=1001):
            self.event("quota", source="codex", battery_windows=[{"used_percentage": 21}])
            view = server.view()
            self.assertEqual((view["state"], view["quota_app"]), ("idle", "codex"))
            self.assertEqual([item["app"] for item in view["quotas"]], ["claude"])

    def test_quota_prefers_the_shortest_window_then_falls_back_as_it_expires(self):
        self.event("UserPromptSubmit", source="claude")
        with patch.object(server.time, "time", return_value=10):
            self.event("quota", source="claude", battery_windows=[
                {"used_percentage": 55, "resets_at": 40, "window_seconds": 31 * 86400},
                {"used_percentage": 70, "resets_at": 30, "window_seconds": 7 * 86400},
                {"used_percentage": 30, "resets_at": 20, "window_seconds": 5 * 3600},
            ])
        for at, level in ((10, "normal"), (20, "low"), (30, "normal"), (40, "unknown")):
            with patch.object(server.time, "time", return_value=at):
                self.assertEqual(server.view()["battery"], level)

    def test_short_window_has_priority_even_when_the_weekly_reset_is_sooner(self):
        windows = [(70, 11, 7 * 86400), (5, 20, 5 * 3600)]
        self.assertEqual(server.current_battery(windows, 10), "normal")

    def test_low_remaining_quota_warns_for_any_current_window(self):
        with patch.object(server.time, "time", return_value=10):
            self.event("UserPromptSubmit", source="codex")
            for used, level in ((89.99, "normal"), (90, "critical"), (100, "critical")):
                self.event("quota", source="codex", battery_windows=[
                    {"used_percentage": 25, "resets_at": 30, "window_seconds": 5 * 3600},
                    {"used_percentage": used, "resets_at": 20, "window_seconds": 31 * 86400},
                ])
                view = server.view()
                self.assertEqual((view["state"], view["battery"]), ("work", level))
        with patch.object(server.time, "time", return_value=20):
            self.assertEqual(server.view()["battery"], "normal")

    def test_quota_rings_follow_each_live_window_of_the_visible_provider(self):
        self.assertEqual(server.window_label(3 * 3600), "3h")
        self.assertEqual(server.window_label(5 * 3600), "5h")
        self.assertEqual(server.window_label(24 * 3600), "1d")
        self.assertEqual(server.window_label(7 * 86400), "1 sem")
        self.assertEqual(server.window_label(31 * 86400), "1 mes")
        self.assertEqual(server.window_label(float("inf")), "gasto")
        self.assertEqual(server.view()["windows"], [])

        self.event("UserPromptSubmit", source="codex", title="Codex")
        self.event("UserPromptSubmit", source="claude", title="Claude")
        with patch.object(server.time, "time", return_value=10):
            self.event("quota", source="codex", battery_windows=[
                {"used_percentage": 84, "resets_at": 80, "window_seconds": 5 * 3600},
            ])
            self.event("quota", source="claude", battery_windows=[
                {"used_percentage": 12, "resets_at": 90},
                {"used_percentage": 55, "resets_at": 40, "window_seconds": 31 * 86400},
                {"used_percentage": 70, "resets_at": 30, "window_seconds": 7 * 86400},
                {"used_percentage": 30, "resets_at": 20, "window_seconds": 5 * 3600},
            ])
            self.assertEqual(server.view()["title"], "Trabajando · Claude")
            self.assertEqual(server.view()["windows"], [
                {"used": 30, "label": "5h"},
                {"used": 70, "label": "1 sem"},
                {"used": 55, "label": "1 mes"},
                {"used": 12, "label": "gasto"},
            ])
        with patch.object(server.time, "time", return_value=20):
            self.assertEqual(
                [item["label"] for item in server.view()["windows"]],
                ["1 sem", "1 mes", "gasto"],
            )
        with patch.object(server.time, "time", return_value=90):
            self.assertEqual(server.view()["windows"], [])
            self.assertEqual(server.view()["battery"], "unknown")

    def test_copilot_uses_chat_allowance_when_premium_bucket_is_not_allocated(self):
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        result = {"quotaSnapshots": {
            "completions": {"entitlementRequests": 100, "remainingPercentage": 0},
            "premium_interactions": {"entitlementRequests": 0, "hasQuota": False, "remainingPercentage": 0},
            "chat": {"entitlementRequests": 50, "remainingPercentage": 76, "resetDate": now.isoformat()},
        }}
        self.assertEqual(copilot_window(result, now.timestamp()), {
            "used_percentage": 24,
            "resets_at": datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp(),
            "window_seconds": 31 * 86400,
        })

    def test_copilot_keeps_a_real_exhausted_premium_allowance(self):
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        result = {"quotaSnapshots": {
            "premium_interactions": {"entitlementRequests": 100, "hasQuota": False, "remainingPercentage": 0},
            "chat": {"entitlementRequests": 50, "remainingPercentage": 76},
        }}
        self.assertEqual(copilot_window(result, now.timestamp())["used_percentage"], 100)

    def test_codex_quota_uses_the_latest_account_windows_and_keeps_resets(self):
        def line(limit_id, percent):
            return json.dumps({
                "timestamp": "2026-12-02T19:00:00Z",
                "type": "event_msg",
                "payload": {"type": "token_count", "rate_limits": {
                    "limit_id": limit_id,
                    "primary": {"used_percent": percent, "resets_at": 1796250000, "window_minutes": 300},
                    "secondary": {"used_percent": 0, "resets_at": 1796850000, "window_minutes": 10080},
                }},
            })

        with tempfile.TemporaryDirectory() as temp_dir:
            transcript = Path(temp_dir) / "rollout.jsonl"
            transcript.write_text("\n".join([line("codex", 20), line("codex", 84), line("other", 100)]),
                                  encoding="utf-8")
            self.assertEqual(codex_quota(transcript)["battery_windows"], [
                {"used_percentage": 84, "resets_at": 1796250000, "window_seconds": 5 * 3600},
                {"used_percentage": 0, "resets_at": 1796850000, "window_seconds": 7 * 86400},
            ])

    def test_short_completion_and_request_both_survive_between_polls(self):
        self.event("beforeSubmitPrompt")
        self.event("stop")
        self.event("beforeSubmitPrompt", generation="turn-2")
        self.event("permissionRequest", generation="turn-2")
        self.event("postToolUse", generation="turn-2")

        view = server.view()
        self.assertEqual(view["state"], "work")
        self.assertEqual([cue["type"] for cue in view["cues"]], ["done", "attention"])
        self.assertLess(view["cues"][0]["id"], view["cues"][1]["id"])
        self.assertEqual(server.view()["cues"], view["cues"])

    def test_only_the_matching_cursor_turn_closes(self):
        self.event("postToolUse")
        self.event("beforeSubmitPrompt", session="other", generation="turn-2")
        server.close_cursor_turns({"unrelated"})
        self.assertEqual(server.SESSIONS["cursor:chat"]["state"], "work")
        server.close_cursor_turns({"turn-1"})
        self.assertEqual(server.SESSIONS["cursor:chat"]["state"], "done")
        self.assertEqual(server.view()["state"], "work")

    def test_late_reports_do_not_reopen_completed_turn(self):
        self.event("beforeSubmitPrompt")
        server.close_cursor_turns({"turn-1"})
        self.event("preToolUse")
        self.event("postToolUse")
        self.event("subagentStop", session="child", generation="child-turn", parent="chat")
        self.event("stop")
        self.assertEqual(server.view()["state"], "done")

    def test_tool_hooks_carrying_the_chat_id_as_generation_do_not_hide_the_stop(self):
        self.event("beforeSubmitPrompt")
        self.event("preToolUse", generation="chat", tool="Shell")
        self.event("postToolUse", generation="chat", tool="Shell")
        self.event("afterAgentResponse")
        self.event("stop")
        self.assertEqual(server.view()["state"], "done")
        self.assertEqual([cue["type"] for cue in server.CUES], ["done"])

    def test_activity_starts_new_cursor_turn_even_without_prompt_hook(self):
        self.event("beforeSubmitPrompt")
        self.event("afterAgentResponse")
        self.event("postToolUse", generation="turn-2")
        self.event("preToolUse")
        self.event("stop")
        server.close_cursor_turns({"turn-1"})
        self.assertEqual(server.view()["state"], "work")
        server.close_cursor_turns({"turn-2"})
        self.assertEqual(server.view()["state"], "done")

    def test_subagent_events_keep_legacy_client_turns_finished(self):
        self.event("userPromptSubmitted", source="copilot", generation="")
        self.event("agentStop", source="copilot", generation="")
        self.event("subagentStop", source="copilot", generation="", session="child", parent="chat")
        self.assertEqual(server.view()["state"], "done")
        self.event("userPromptSubmitted", source="copilot", generation="")
        self.assertEqual(server.view()["state"], "work")

    def test_report_after_the_turn_ended_does_not_stay_working(self):
        # Cursor sent a hook for a chat whose last turn had already ended.
        self.event("postToolUse", generation="chat")
        reported = server.SESSIONS["cursor:chat"]["updated"]
        idle = {"chat": reported - 900}
        server.close_cursor_turns(set(), idle, now=reported + 5)
        self.assertEqual(server.view()["state"], "work")
        server.close_cursor_turns(set(), idle, now=reported + 20)
        self.assertEqual(server.view()["state"], "idle")
        self.assertEqual(self.cue_types(), [])

    def test_turn_ended_in_molten_log_finishes_session(self):
        self.event("beforeSubmitPrompt", generation="unknown-turn")
        reported = server.SESSIONS["cursor:chat"]["updated"]
        server.close_cursor_turns(set(), {"chat": reported + 30}, now=reported + 31)
        self.assertEqual(server.view()["state"], "done")
        self.assertEqual(self.cue_types(), ["done"])

    def test_running_molten_turn_keeps_session_working(self):
        self.event("beforeSubmitPrompt")
        reported = server.SESSIONS["cursor:chat"]["updated"]
        server.close_cursor_turns(set(), {}, now=reported + 600)
        self.assertEqual(server.view()["state"], "work")

    def test_reads_molten_turn_records(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            logs, molten = root / "logs", root / "molten"
            logs.mkdir()
            molten.mkdir()
            log = molten / "molten.log"
            line = '{}Z [engine] info [composer] agent.turn.{} {{"request_id":"{}","conversation_id":"{}"}}\n'
            log.write_text(
                line.format("2026-12-06T18:58:49.088", "start", "r1", "chat")
                + line.format("2026-12-06T18:59:46.017", "outcome", "r1", "chat")
                + line.format("2026-12-06T19:01:47.083", "start", "r2", "other"),
                encoding="utf-8",
            )
            reader = CursorCompletions(logs, molten)
            self.assertEqual(reader.completed({"r1", "r2"}), {"r1"})
            ended = datetime(2026, 12, 6, 18, 59, 46, 17000, tzinfo=timezone.utc).timestamp()
            self.assertEqual(reader.idle({"chat", "other"}), {"chat": ended})
            with log.open("a", encoding="utf-8") as handle:
                handle.write(line.format("2026-12-06T19:20:00.000", "start", "r3", "chat"))
            reader.completed(set())
            self.assertEqual(reader.idle({"chat"}), {})

    def test_reads_complete_success_records_and_handles_rotation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            log = root / "run/window1/exthost/anysphere.cursor-agent-host/Cursor Agent Host.1.log"
            log.parent.mkdir(parents=True)
            prefix = b"2026-12-02 01:30:33.909 [info] [managed_local_agent_retries] "
            log.write_bytes(prefix + b'Request failed {"requestId":"turn-1"}\n'
                            + prefix + b'Request successful {"requestId":"turn-2"}')
            reader = CursorCompletions(root)
            self.assertEqual(reader.completed({"turn-1", "turn-2"}), set())
            with log.open("ab") as handle:
                handle.write(b"\n")
            self.assertEqual(reader.completed({"turn-1", "turn-2"}), {"turn-2"})
            self.assertEqual(reader.completed({"turn-2"}), {"turn-2"})
            log.write_bytes(prefix + b'Request successful {"requestId":"turn-3"}\n')
            self.assertEqual(reader.completed({"turn-2", "turn-3"}), {"turn-3"})


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        server.SESSIONS.clear()
        server.ENDED_SESSIONS.clear()
        server.BATTERY.clear()
        server.CUES.clear()

    def event(self, name, session="a", source="claude", **details):
        server.on_event({"source": source, "session": session, "event": name, **details})

    def launch(self, label="npm run dev", session="a"):
        self.event("PreToolUse", session=session, tool="Bash")
        self.event("PostToolUse", session=session, tool="Bash", background=label)

    def test_report_marks_tools_left_running(self):
        label = report.background_label
        self.assertEqual(label("Bash", {"command": "npm run dev", "run_in_background": True}), "npm run dev")
        self.assertEqual(label("Agent", {"description": "Revisar tests", "prompt": "x",
                                         "run_in_background": True}), "Revisar tests")
        self.assertEqual(label("run_terminal_cmd", {"command": "pytest", "is_background": True}), "pytest")
        self.assertEqual(label("bash", '{"command": "make", "mode": "async"}'), "make")
        self.assertEqual(label("Monitor", {"description": "Esperar el build"}), "Esperar el build")
        self.assertTrue(label("Bash", {"command": "x" * 200, "run_in_background": True}).endswith("…"))
        self.assertEqual(label("Bash", {"command": "ls"}), "")
        self.assertEqual(label("Bash", {"command": "ls", "run_in_background": False}), "")
        self.assertEqual(label("Bash", "no es json"), "")

    def test_report_reads_what_the_response_says_is_running(self):
        # Cursor CLI (Grok Build), seen 2026-12-08.
        label = report.background_label
        self.assertEqual(label("run_terminal_command", {"command": "ping -n 40 127.0.0.1", "block_until_ms": 0}),
                         "ping -n 40 127.0.0.1")
        self.assertEqual(label("run_terminal_command", {"command": "npm start"},
                               {"type": "BackgroundTaskStarted", "status": "running"}), "npm start")
        self.assertEqual(label("run_terminal_command", {"command": "ls"}, {"type": "Shell", "status": "completed"}), "")

    def test_report_spots_commands_that_detach_what_they_start(self):
        label = report.background_label
        detached = [
            "Start-Process -FilePath ping.exe -ArgumentList '-n','30' -WindowStyle Hidden",
            "nohup npm run dev > log 2>&1",
            "npm run dev &",
            "Start-Job { python server.py }",
        ]
        for command in detached:
            self.assertTrue(label("Bash", {"command": command}), command)
        attached = [
            "Start-Process notepad -Wait",
            "Start-Process https://example.com",
            "Start-Process -FilePath 'https://example.com'",
            "make && make test",
            "ls 2>&1",
        ]
        for command in attached:
            self.assertEqual(label("Bash", {"command": command}), "", command)

    def test_report_reads_ids_of_launches_and_stops(self):
        # Claude Code, seen 2026-12-08: the launch answers backgroundTaskId, TaskStop takes task_id.
        self.assertEqual(report.background_id({"stdout": "", "backgroundTaskId": "bi4f0qgn5"}), "bi4f0qgn5")
        self.assertEqual(report.background_id({"type": "BackgroundTaskStarted", "task_id": "03df"}), "03df")
        self.assertEqual(report.background_id(
            {"textResultForLlm": "<command started in detached background with shellId: 0>"}), "0")
        self.assertEqual(report.background_id(None), "")
        self.assertEqual(report.stopped_ids("TaskStop", {"task_id": "bi4f0qgn5"}), ["bi4f0qgn5"])
        self.assertEqual(report.stopped_ids("kill_command_or_subagent", {"task_ids": ["a", "b"]}), ["a", "b"])
        self.assertEqual(report.stopped_ids("stop_powershell", {"shellId": "0"}), ["0"])
        self.assertEqual(report.stopped_ids("Bash", {"task_id": "x"}), [])

    def test_report_marks_browser_calls_that_may_ask(self):
        self.assertTrue(report.may_prompt("mcp__Claude_Browser__preview_start", {"url": "file:///C:/x.html"}))
        self.assertTrue(report.may_prompt("mcp__Claude_Browser__navigate", {"url": "https://example.com"}))
        self.assertTrue(report.may_prompt("mcp__remote-devices__Claude_Browser__request_access", {}))
        self.assertFalse(report.may_prompt("mcp__Claude_Browser__preview_start", {"name": "web"}))
        self.assertFalse(report.may_prompt("mcp__Claude_Browser__computer", {}))

    def test_launch_stopped_in_the_same_turn_leaves_nothing_running(self):
        self.event("UserPromptSubmit")
        self.event("PostToolUse", tool="Bash", background="python -m http.server", background_id="t1")
        self.event("PostToolUse", tool="Bash", background="npm run dev", background_id="t2")
        self.event("PostToolUse", tool="TaskStop", stopped=["t1"])
        self.event("Stop")
        self.assertEqual(server.SESSIONS["claude:a"]["launched"], ["npm run dev"])
        self.event("UserPromptSubmit")
        self.event("PostToolUse", tool="Bash", background="ping", background_id="t3")
        self.event("PostToolUse", tool="TaskStop", stopped=["t3"])
        self.event("Stop")
        # npm run dev, from the turn before, is still running.
        item = server.SESSIONS["claude:a"]
        self.assertEqual((item["state"], item["launched"]), ("background", ["npm run dev"]))
        self.event("UserPromptSubmit")
        self.event("PostToolUse", tool="TaskStop", stopped=["t2"])
        self.event("Stop")
        self.assertEqual(server.SESSIONS["claude:a"]["state"], "done")

    def test_prompt_notifications_need_you_and_the_rest_are_ignored(self):
        self.event("UserPromptSubmit")
        self.event("Notification", notification="idle_prompt")
        self.event("Stop")
        self.event("Notification", notification="idle_prompt")
        self.assertEqual(server.SESSIONS["claude:a"]["state"], "done")
        self.event("UserPromptSubmit")
        self.event("Notification", notification="permission_prompt")
        self.assertEqual(server.SESSIONS["claude:a"]["state"], "attention")
        self.assertEqual([cue["type"] for cue in server.view()["cues"]], ["done", "attention"])

    def test_browser_call_stuck_on_its_dialog_needs_you(self):
        tool = "mcp__Claude_Browser__preview_start"
        started = {"source": "claude", "session": "a", "event": "PreToolUse", "tool": tool,
                   "tool_call": "c1", "may_prompt": True}
        self.event("UserPromptSubmit")
        timers = []
        with patch.object(server.threading, "Timer", side_effect=lambda *a: timers.append(a) or unittest.mock.Mock()):
            server.on_event(started)
            server.watch_slow_prompt(started)
            server.watch_slow_prompt({**started, "may_prompt": False})
        self.assertEqual(len(timers), 1)
        wait, callback, args = timers[0]
        self.assertEqual(wait, server.SLOW_PROMPT_WAIT)
        callback(*args)
        self.assertEqual(server.SESSIONS["claude:a"]["state"], "attention")
        self.assertIn("attention", [cue["type"] for cue in server.view()["cues"]])
        self.event("PostToolUse", tool=tool, tool_call="c1")
        self.assertEqual(server.SESSIONS["claude:a"]["state"], "work")

    def test_browser_call_that_returns_in_time_stays_quiet(self):
        tool = "mcp__Claude_Browser__navigate"
        self.event("UserPromptSubmit")
        with patch.object(server.time, "time", return_value=1000):
            self.event("PreToolUse", tool=tool, tool_call="c1")
        with patch.object(server.time, "time", return_value=1002):
            self.event("PostToolUse", tool=tool, tool_call="c1")
        server.late_attention({"source": "claude", "session": "a", "event": "PermissionRequest",
                               "tool": tool, "tool_call": "c1"}, 1000)
        self.assertEqual(server.SESSIONS["claude:a"]["state"], "work")

    def test_codex_command_still_running_at_the_end_of_the_turn(self):
        details = {"source": "codex"}
        self.event("UserPromptSubmit", **details)
        self.event("PreToolUse", tool="Bash", running="ping -n 40 127.0.0.1", **details)
        self.event("PreToolUse", tool="Bash", running="git status", **details)
        self.event("PostToolUse", tool="Bash", **details)
        self.event("Stop", **details)
        item = server.SESSIONS["codex:a"]
        self.assertEqual(item["state"], "background")
        self.assertEqual(item["launched"], ["ping -n 40 127.0.0.1"])
        self.assertEqual(item["open_calls"], {})
        # The next turn starts clean.
        self.event("UserPromptSubmit", **details)
        self.event("Stop", **details)
        self.assertEqual(server.SESSIONS["codex:a"]["state"], "done")

    def test_codex_calls_pair_by_id(self):
        details = {"source": "codex"}
        self.event("UserPromptSubmit", **details)
        self.event("PreToolUse", tool="Bash", tool_call="1", running="npm run dev", **details)
        self.event("PreToolUse", tool="Bash", tool_call="2", running="git status", **details)
        self.event("PostToolUse", tool="Bash", tool_call="2", **details)
        self.event("Stop", **details)
        self.assertEqual(server.SESSIONS["codex:a"]["launched"], ["npm run dev"])

    def test_codex_turn_closed_from_its_rollout_keeps_open_calls(self):
        with patch.object(server.time, "time", return_value=1000):
            self.event("UserPromptSubmit", source="codex")
            self.event("PreToolUse", source="codex", tool="Bash", running="npm run dev")
        server.close_codex_turns({"a": 1001}, now=1000 + server.CODEX_IDLE_GRACE)
        item = server.SESSIONS["codex:a"]
        self.assertEqual((item["state"], item["launched"]), ("background", ["npm run dev"]))

    def test_turn_that_left_something_running_ends_in_background_and_announces_it(self):
        self.event("UserPromptSubmit")
        self.launch()
        self.event("Stop")

        view = server.view()
        self.assertEqual(view["state"], "background")
        self.assertEqual(view["detail"], "Dejó corriendo: npm run dev")
        self.assertEqual([cue["type"] for cue in view["cues"]], ["done"])
        self.assertTrue(view["cues"][0]["label"].endswith("sigue en segundo plano"))

    def test_turn_without_background_work_is_done(self):
        self.event("UserPromptSubmit")
        self.event("PostToolUse", tool="Bash")
        self.event("Stop")
        self.assertEqual(server.view()["state"], "done")

    def test_waking_up_works_and_a_quiet_second_turn_is_done(self):
        self.event("UserPromptSubmit")
        self.launch("pytest")
        self.event("Stop")
        # The tests finished and woke the agent: no prompt, just its tools.
        self.event("PreToolUse", tool="Read")
        self.assertEqual(server.view()["state"], "work")
        self.event("Stop")
        self.assertEqual(server.view()["state"], "done")
        self.assertEqual(len(server.view()["cues"]), 2)

    def test_background_ranks_between_working_and_done(self):
        self.event("UserPromptSubmit", session="a")
        self.launch(session="a")
        self.event("Stop", session="a")
        self.event("UserPromptSubmit", session="b")
        self.assertEqual(server.view()["state"], "work")
        self.event("Stop", session="b")
        view = server.view()
        # b's turn still announces itself, but what's left running shows.
        self.assertEqual(view["state"], "background")
        self.assertEqual([cue["type"] for cue in view["cues"]], ["done", "done"])
        chats = [chat["state"] for chat in server.chat_list()]
        self.assertEqual(sorted(chats), ["background", "done"])

    def test_report_reads_which_background_task_woke_the_agent(self):
        prompt = ("<task-notification>\n<task-id>btchcabc5</task-id>\n<status>completed</status>\n"
                  "</task-notification>\n<task-notification><task-id>b31</task-id></task-notification>")
        self.assertEqual(report.finished_ids(prompt), ["btchcabc5", "b31"])
        self.assertEqual(report.finished_ids("arreglá los tests"), [])

    def test_report_reads_cursor_cli_background_tasks(self):
        prompt = '<system-reminder>\nBackground task "3cbe2be0-e8e4" completed (exit code: 0).</system-reminder>'
        self.assertEqual(report.finished_ids(prompt), ["3cbe2be0-e8e4"])
        prompt = ('<system_notification>\nShell command "Launch first ping command" (shellId: 0) '
                  'has completed successfully.\n</system_notification>')
        self.assertEqual(report.finished_ids(prompt), ["0"])
        tasks = [{"id": "a", "status": "running", "command": "ping -n 50 127.0.0.1"},
                 {"id": "b", "status": "completed", "command": "ping -n 8 127.0.0.1"}]
        self.assertEqual(report.running_tasks(tasks), [{"id": "a", "label": "ping -n 50 127.0.0.1"}])
        self.assertIsNone(report.running_tasks(None))

    def test_cursor_cli_stop_says_what_is_still_running(self):
        details = {"source": "cursor-cli"}
        self.event("UserPromptSubmit", **details)
        self.event("PostToolUse", tool="run_terminal_command", background="ping 8", background_id="x", **details)
        self.event("Stop", running_tasks=[{"id": "y", "label": "ping 50"}], **details)
        item = server.SESSIONS["cursor-cli:a"]
        self.assertEqual((item["state"], item["launched"]), ("background", ["ping 50"]))
        self.event("UserPromptSubmit", finished=["y"], **details)
        self.event("Stop", running_tasks=[], **details)
        self.assertEqual(server.SESSIONS["cursor-cli:a"]["state"], "done")

    def test_waking_for_one_task_keeps_the_other_still_running(self):
        self.event("UserPromptSubmit")
        for task, label in (("bats", "run-bats.sh"), ("win", "paridad windows")):
            self.event("PostToolUse", tool="Bash", background=label, background_id=task)
        self.event("Stop")
        self.event("UserPromptSubmit", finished=["bats"])
        self.event("PostToolUse", tool="Bash")
        self.event("Stop")
        self.assertEqual(server.view()["state"], "background")
        self.assertEqual(server.SESSIONS["claude:a"]["launched"], ["paridad windows"])
        self.event("UserPromptSubmit", finished=["win"])
        self.event("Stop")
        self.assertEqual(server.view()["state"], "done")

    def test_background_survives_session_start_and_late_subagent_stop(self):
        self.event("UserPromptSubmit")
        self.launch()
        self.event("Stop")
        self.event("SessionStart")
        self.event("SubagentStop")
        self.assertEqual(server.SESSIONS["claude:a"]["state"], "background")

    def test_background_goes_idle_after_its_own_timeout(self):
        with patch.object(server.time, "time", return_value=1000):
            self.event("UserPromptSubmit")
            self.launch()
            self.event("Stop")
        with patch.object(server.time, "time", return_value=1000 + server.DONE_TIMEOUT):
            self.assertEqual(server.view()["state"], "background")
        with patch.object(server.time, "time", return_value=1000 + server.BACKGROUND_TIMEOUT):
            self.assertEqual(server.view()["state"], "idle")
            self.assertEqual(server.SESSIONS["claude:a"]["launched"], [])

    def test_cursor_stop_after_its_response_keeps_background(self):
        details = {"source": "cursor", "generation": "turn-1"}
        self.event("beforeSubmitPrompt", **details)
        self.event("postToolUse", tool="run_terminal_cmd", background="npm start", **details)
        self.event("afterAgentResponse", **details)
        self.event("stop", **details)
        self.assertEqual(server.SESSIONS["cursor:a"]["state"], "background")
        self.assertEqual(len(server.view()["cues"]), 1)

    def test_turn_closed_from_logs_keeps_what_it_left_running(self):
        self.event("beforeSubmitPrompt", source="cursor", generation="turn-1")
        self.event("postToolUse", source="cursor", generation="turn-1", background="npm start")
        server.close_cursor_turns({"turn-1"})
        self.assertEqual(server.SESSIONS["cursor:a"]["state"], "background")
        self.assertTrue(server.view()["cues"][0]["label"].endswith("sigue en segundo plano"))


class CodexCompletionTests(unittest.TestCase):
    THREAD = "00000000-0000-4000-8000-000000000001"

    def setUp(self):
        server.SESSIONS.clear()
        server.ENDED_SESSIONS.clear()
        server.CUES.clear()

    @staticmethod
    def record(kind, when):
        stamp = datetime.fromtimestamp(when, timezone.utc).isoformat().replace("+00:00", "Z")
        return json.dumps({"timestamp": stamp, "type": "event_msg", "payload": {"type": kind}}) + "\n"

    def test_rollout_reports_the_last_turn_end(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "2026/12/07" / f"rollout-2026-12-07T22-13-06-{self.THREAD}.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(self.record("task_started", 100), encoding="utf-8")
            reader = CodexCompletions(root)
            self.assertEqual(reader.idle({self.THREAD}), {})
            with path.open("a", encoding="utf-8") as rollout:
                rollout.write(self.record("token_count", 101) + self.record("task_complete", 102))
            self.assertEqual(reader.idle({self.THREAD}), {self.THREAD: 102})
            with path.open("a", encoding="utf-8") as rollout:
                rollout.write(self.record("task_started", 110))
            self.assertEqual(reader.idle({self.THREAD}), {})
            self.assertEqual(reader.idle({"no-such-thread"}), {})

    def test_a_killed_open_turn_is_stalled_once_its_file_goes_quiet(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "2026/12/07" / f"rollout-2026-12-07T22-13-06-{self.THREAD}.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(self.record("task_started", 100), encoding="utf-8")
            reader = CodexCompletions(root)
            self.assertEqual(reader.stalled({self.THREAD}), set())
            os.utime(path, (100, 100))
            self.assertEqual(reader.stalled({self.THREAD}, now=100 + STALL), {self.THREAD})
            with path.open("a", encoding="utf-8") as rollout:
                rollout.write(self.record("task_complete", 102))
            os.utime(path, (100, 100))
            # A turn that did end is idle's job, not a stall.
            self.assertEqual(reader.stalled({self.THREAD}, now=100 + STALL), set())

    def test_headless_codex_turn_closes_from_its_rollout(self):
        # codex exec sends only the hooks of the turn's start.
        server.on_event({"source": "codex", "session": self.THREAD, "event": "UserPromptSubmit"})
        sid = f"codex:{self.THREAD}"
        reported = server.SESSIONS[sid]["updated"]
        idle = {self.THREAD: reported + 1}
        server.close_codex_turns(idle, now=reported + 2)
        self.assertEqual(server.SESSIONS[sid]["state"], "work")
        server.close_codex_turns(idle, now=reported + server.CODEX_IDLE_GRACE + 1)
        self.assertEqual(server.SESSIONS[sid]["state"], "done")
        self.assertEqual([cue["type"] for cue in server.view()["cues"]], ["done"])

    def test_codex_turn_closes_when_its_process_is_gone(self):
        # Its rollout can lack the turn's end too: Codex exited before writing it.
        server.on_event({"source": "codex", "session": self.THREAD, "event": "UserPromptSubmit"})
        sid = f"codex:{self.THREAD}"
        server.close_codex_turns({}, set())
        self.assertEqual(server.SESSIONS[sid]["state"], "work")
        server.close_codex_turns({}, {sid})
        self.assertEqual(server.SESSIONS[sid]["state"], "done")

    def test_codex_without_its_own_pid_closes_when_the_recorded_processes_are_gone(self):
        # codex exec can die before task_complete, and this run never named codex.exe.
        server.ORIGINS.clear()
        server.on_event({
            "source": "codex", "session": self.THREAD, "event": "UserPromptSubmit",
            "origin": {"pids": [10, 20], "console": 0},
        })
        sid = f"codex:{self.THREAD}"
        alive = {20: (1, "powershell.exe")}
        self.assertNotIn(sid, server.departed_codex({sid: server.ORIGINS[sid]}, alive))
        self.assertEqual(server.departed_codex({sid: server.ORIGINS[sid]}, {}), {sid})
        # A recorded agent pid still wins: a living codex.exe is not gone.
        running = {sid: {"agent": 7, "pids": [10]}}
        self.assertEqual(server.departed_codex(running, {7: (1, "codex.exe")}), set())
        self.assertEqual(server.departed_codex(running, {}), {sid})
        server.close_codex_turns({}, {sid})
        self.assertEqual(server.SESSIONS[sid]["state"], "done")

    def test_open_turn_closes_when_its_rollout_stops_and_codex_is_not_running(self):
        # The parent (Claude) can still be open; the exec itself never named codex.exe.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "2026/12/07" / f"rollout-2026-12-07T22-15-01-{self.THREAD}.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(self.record("task_started", 100), encoding="utf-8")
            os.utime(path, (100, 100))
            server.ORIGINS.clear()
            server.on_event({
                "source": "codex", "session": self.THREAD, "event": "UserPromptSubmit",
                "origin": {"pids": [10, 20], "console": 0},
            })
            sid = f"codex:{self.THREAD}"
            reader = CodexCompletions(root)
            table = {20: (1, "claude.exe")}
            # The file's mtime is years behind the clock, and Claude is still open.
            self.assertEqual(server.codex_to_close({sid: server.ORIGINS[sid]}, table, reader), {sid})
            # A living codex.exe is not closed just because the file is old.
            self.assertEqual(
                server.codex_to_close({sid: {"agent": 7, "pids": [20]}}, {7: (1, "codex.exe")}, reader),
                set())


class TabletPromptTests(unittest.TestCase):
    def setUp(self):
        server.SESSIONS.clear()
        server.ENDED_SESSIONS.clear()
        server.BATTERY.clear()
        server.CUES.clear()
        server.PROMPTS.items.clear()
        server.ORIGINS.clear()
        server.ACKED.clear()
        server.NATIVE_TITLES.clear()
        server.AWAY.update(since=None, locked=False)
        self.idle = patch.object(server.pc_actions, "idle_seconds", return_value=0.0)
        self.idle.start()
        self.focus = patch.object(server.pc_actions, "focus_session", return_value=True)
        self.focused = self.focus.start()

    def tearDown(self):
        self.idle.stop()
        self.focus.stop()

    def ask(self, session="a", tool="Bash", tool_input=None, source="claude", **extra):
        payload = {
            "source": source, "session": session, "tool": tool,
            "tool_input": {"command": "npm test"} if tool_input is None else tool_input,
            "project": "glitch", **extra,
        }
        return server.ask(payload)

    def cards(self):
        return server.view(private=True)["cards"]

    def test_copilot_housekeeping_never_shows(self):
        self.assertEqual(self.ask(tool="rename_session", source="copilot", tool_input={"title": "Hola"}),
                         {"skip": "housekeeping tool"})
        self.assertEqual(self.cards(), [])
        self.assertNotEqual(server.view()["state"], "attention")

    def test_request_at_the_pc_shows_attention_only_if_the_agent_keeps_waiting(self):
        with patch.object(server, "LATE_ATTENTION", 0.05):
            # Approved by itself (allow all): the tool runs right away, no "?".
            self.assertIn("skip", self.ask(source="codex"))
            server.on_event({"source": "codex", "session": "a", "event": "PostToolUse", "tool": "Bash"})
            time.sleep(0.2)
            self.assertEqual(server.view()["state"], "work")
            # Still waiting at the PC: then it is attention.
            self.assertIn("skip", self.ask(source="codex", session="b"))
            time.sleep(0.2)
            self.assertEqual(server.view()["state"], "attention")
        self.assertEqual(self.cards()[0]["tool"], "Te espera en la PC")

    def test_as_a_monitor_the_tablet_only_sounds(self):
        before = self.ask(session="before")["id"]
        self.addCleanup(server.monitor.SHOWING.clear)
        server.monitor.SHOWING.set()
        server.release_prompts()
        # What was waiting on the tablet goes back to the PC, and so does what comes next.
        self.assertEqual(server.poll(before, 0)["status"], "skipped")
        cues = len(server.CUES)
        self.assertIn("skip", self.ask(session="after"))
        self.assertEqual(self.cards(), [])
        self.assertEqual(len(server.CUES), cues + 1)
        server.monitor.SHOWING.clear()
        self.assertTrue(self.cards())

    def test_permission_card_shows_the_command_and_answers_the_hook(self):
        prompt_id = self.ask()["id"]
        [card] = self.cards()
        self.assertEqual(card["kind"], "permission")
        self.assertEqual(card["title"], "Claude Code · glitch")
        self.assertEqual(card["tool"], "Ejecutar un comando")
        self.assertEqual(card["detail"], "npm test")
        self.assertEqual(server.view()["state"], "attention")
        self.assertIsNone(server.answer({"id": prompt_id, "decision": "allow"}))
        self.assertEqual(server.poll(prompt_id, 0), {"status": "answered", "answer": {"decision": "allow"}})
        self.assertEqual(self.cards(), [])
        self.assertEqual(server.view()["state"], "work")

    def test_cards_are_private(self):
        self.ask()
        self.assertNotIn("cards", server.view())

    def test_requests_keep_their_order_and_a_second_answer_is_refused(self):
        first = self.ask(session="a")["id"]
        second = self.ask(session="b", tool="Write", tool_input={"file_path": "C:/x.txt", "content": "x"})["id"]
        self.assertEqual([card["id"] for card in self.cards()], [first, second])
        self.assertIsNone(server.answer({"id": first, "decision": "deny"}))
        self.assertEqual(server.answer({"id": first, "decision": "allow"}), "gone")
        self.assertEqual([card["id"] for card in self.cards()], [second])
        self.assertEqual(server.answer({"id": second, "decision": "maybe"}), "bad decision")

    def test_answering_at_the_pc_withdraws_the_card(self):
        prompt_id = self.ask(tool_input={"command": "npm test"})
        prompt_id = prompt_id["id"]
        other = self.ask(tool_input={"command": "git status"})["id"]
        server.on_event({
            "source": "claude", "session": "a", "event": "PostToolUse", "tool": "Bash",
            "tool_input_hash": server.input_hash({"command": "npm test"}),
        })
        self.assertEqual(server.poll(prompt_id, 0)["status"], "withdrawn")
        self.assertEqual(server.poll(other, 0)["status"], "pending")
        server.on_event({"source": "claude", "session": "a", "event": "UserPromptSubmit"})
        self.assertEqual(server.poll(other, 0)["status"], "withdrawn")

    def test_a_hook_that_stops_polling_leaves_the_tablet(self):
        with patch.object(server.time, "time", return_value=1000):
            prompt_id = self.ask()["id"]
        with patch.object(server.time, "time", return_value=1000 + 6):
            self.assertEqual(server.view(private=True)["cards"], [])
            self.assertEqual(server.PROMPTS.items[prompt_id]["status"], "abandoned")

    def test_question_answers_use_the_labels_and_commas(self):
        questions = {"questions": [
            {"question": "¿Qué base?", "header": "DB", "options": [{"label": "SQLite"}, {"label": "Postgres"}]},
            {"question": "¿Qué sumo?", "multiSelect": True,
             "options": [{"label": "Tests"}, {"label": "Docs"}, {"label": "CI"}]},
        ]}
        prompt_id = self.ask(tool="AskUserQuestion", tool_input=questions)["id"]
        [card] = self.cards()
        self.assertEqual(card["kind"], "question")
        self.assertEqual([q["options"] for q in card["questions"]], [["SQLite", "Postgres"], ["Tests", "Docs", "CI"]])
        self.assertEqual(server.answer({"id": prompt_id, "answers": {"¿Qué base?": "Mongo", "¿Qué sumo?": ["CI"]}}),
                         "bad answers")
        self.assertEqual(server.answer({"id": prompt_id, "answers": {"¿Qué base?": ["SQLite", "Postgres"],
                                                                      "¿Qué sumo?": ["CI"]}}), "bad answers")
        self.assertIsNone(server.answer({"id": prompt_id, "answers": {"¿Qué base?": "SQLite",
                                                                       "¿Qué sumo?": ["CI", "Tests"]}}))
        answer = server.poll(prompt_id, 0)["answer"]
        self.assertEqual(answer, {"answers": {"¿Qué base?": "SQLite", "¿Qué sumo?": "Tests, CI"}})

    def test_question_with_too_many_options_stays_at_the_pc(self):
        questions = {"questions": [{"question": "¿Cuál?", "options": [{"label": str(i)} for i in range(5)]}]}
        self.assertIn("skip", self.ask(tool="AskUserQuestion", tool_input=questions))
        [card] = self.cards()
        self.assertEqual(card["kind"], "attention")
        self.assertIsNone(server.answer({"id": card["id"], "action": "pc"}))
        self.assertTrue(self.focused.called)
        self.assertEqual(self.cards(), [])

    def test_codex_asks_on_the_tablet_only_when_nobody_is_at_the_pc(self):
        self.assertIn("skip", self.ask(source="codex"))
        with patch.object(server.pc_actions, "idle_seconds", return_value=120.0):
            self.assertIn("id", self.ask(source="codex", session="b"))
        server.AWAY["since"] = server.time.time()
        self.assertIn("id", self.ask(source="copilot", session="c"))

    def away_at(self, now, locked, idle=120.0):
        with patch.object(server.time, "time", return_value=now), \
                patch.object(server.monitor, "session_locked", return_value=locked), \
                patch.object(server.pc_actions, "idle_seconds", return_value=idle):
            return server.view(private=True)["away"]

    def leave_at(self, now):
        with patch.object(server.time, "time", return_value=now), patch.object(server.pc_actions, "lock"):
            server.action({"action": "away"})

    def test_away_ends_as_soon_as_the_pc_is_unlocked(self):
        self.leave_at(1000)
        self.assertTrue(self.away_at(1000.2, locked=False))  # Windows has not locked it yet.
        self.assertTrue(self.away_at(1001, locked=True))
        # Unlocked and straight to the tablet, without touching the PC again.
        self.assertFalse(self.away_at(1003, locked=False))
        # Leaving again waits for the new lock.
        self.leave_at(1010)
        self.assertTrue(self.away_at(1010.2, locked=False))

    def test_away_lasts_while_the_pc_is_locked(self):
        self.leave_at(1000)
        self.assertTrue(self.away_at(1001, locked=True))
        # The mouse moved on the lock screen.
        self.assertTrue(self.away_at(4600, locked=True, idle=0.0))

    def test_away_ends_if_the_pc_never_locks(self):
        self.leave_at(1000)
        self.assertFalse(self.away_at(1000 + server.AWAY_GRACE + 1, locked=False))

    def test_answer_at_pc_skips_and_takes_you_to_the_chat(self):
        prompt_id = self.ask(origin={"pids": [42], "console": 0})["id"]
        self.assertIsNone(server.answer({"id": prompt_id, "action": "pc"}))
        self.assertEqual(server.poll(prompt_id, 0)["status"], "skipped")
        self.focused.assert_called_once_with({"pids": [42], "console": 0}, ["", "glitch"], "claude")
        self.assertEqual(self.cards(), [])

    def test_poll_wakes_up_when_answered(self):
        prompt_id = self.ask()["id"]
        timer = threading.Timer(0.1, server.answer, args=({"id": prompt_id, "decision": "allow"},))
        timer.start()
        started = server.time.monotonic()
        self.assertEqual(server.poll(prompt_id, 2.0)["status"], "answered")
        self.assertLess(server.time.monotonic() - started, 1.5)


class CableTests(unittest.TestCase):
    """What the tablet gets through the USB cable."""

    def setUp(self):
        key = patch.object(server, "_KEY", ["k" * 24])
        key.start()
        self.addCleanup(key.stop)
        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.CableHandler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def ask(self, path, method="GET", key="k" * 24, body=None):
        connection = http.client.HTTPConnection(*self.http.server_address, timeout=5)
        try:
            connection.request(method, path, body, {"X-Glitch-Key": key} if key else {})
            reply = connection.getresponse()
            return reply.status, reply.read()
        finally:
            connection.close()

    def test_state_with_the_key(self):
        status, body = self.ask("/state")
        self.assertEqual(status, 200)
        self.assertIn("cards", json.loads(body))
        self.assertIn("cues", json.loads(body))

    def test_nothing_without_the_key(self):
        for key in (None, "x" * 24):
            self.assertEqual(self.ask("/state", key=key)[0], 403)
            self.assertEqual(self.ask("/answer", "POST", key, "{}")[0], 403)

    def test_the_tablet_is_not_this_pc(self):
        self.assertEqual(self.ask("/ask/1")[0], 404)
        for path in ("/ask", "/event"):
            self.assertEqual(self.ask(path, "POST", body="{}")[0], 403)

    def test_an_answer_reaches_the_pc(self):
        with patch.object(server, "answer", return_value=None) as answer, \
                patch.object(server, "saved_after", lambda run: run()), \
                patch.object(server, "write_log"):
            self.assertEqual(self.ask("/answer", "POST", body='{"id": "7"}')[0], 200)
        answer.assert_called_once_with({"id": "7"})

    def raw(self, size):
        """A whole answer with a body of that size, as it goes through the wire."""
        class Wire(list):
            write = list.append

        handler = server.CableHandler.__new__(server.CableHandler)
        handler.wfile, handler.request_version, handler.requestline = Wire(), "HTTP/1.1", ""
        handler._send(200, bytes(size), "image/png")
        return handler.wfile

    def test_no_answer_hangs_adb(self):
        for size in list(range(0, 8000, 7)) + list(range(3000, 3700)):
            pieces = self.raw(size)
            self.assertTrue(b"".join(pieces).endswith(b"\r\n\r\n" + bytes(size)))
            waiting = 0
            for piece in pieces:
                self.assertEqual(len(piece) % 512, 1)
                waiting += len(piece)
                self.assertNotEqual(waiting % 4096 % 512, 0)

    def test_what_does_not_fit_goes_through_wifi(self):
        self.assertIn(b" 200 ", self.raw(30000)[0])
        self.assertIn(b" 503 ", self.raw(server.monitor.WINDOW)[0])

    def test_a_malformed_request_is_padded_too(self):
        with socket.create_connection(self.http.server_address, timeout=5) as sock:
            sock.sendall(b"what\r\n\r\n")
            got = b""
            while data := sock.recv(4096):
                got += data
        self.assertEqual(len(got) % 512, 1)


class StrayCloseTests(unittest.TestCase):
    def setUp(self):
        server.SESSIONS.clear()
        server.ENDED_SESSIONS.clear()

    def test_close_of_an_unknown_chat_does_not_end_another(self):
        server.on_event({"source": "claude", "session": "real", "event": "UserPromptSubmit", "project": "glitch"})
        server.on_event({"source": "claude", "session": "stray", "event": "SessionEnd"})
        server.on_event({"source": "claude", "session": "real", "event": "Stop", "project": "glitch"})
        self.assertEqual(server.SESSIONS["claude:real"]["state"], "done")

    def test_close_with_another_id_from_the_same_folder_still_counts(self):
        server.on_event({"source": "codex", "session": "a", "event": "UserPromptSubmit", "project": "glitch"})
        server.on_event({"source": "codex", "session": "b", "event": "Stop", "project": "glitch"})
        self.assertEqual(server.SESSIONS["codex:a"]["state"], "done")


class AskHookTests(unittest.TestCase):
    def test_outputs_per_agent(self):
        allow = {"decision": "allow"}
        self.assertEqual(ask_hook.output("claude", {}, allow),
                         {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                                 "decision": {"behavior": "allow"}}})
        self.assertEqual(ask_hook.output("copilot", {}, {"decision": "deny"}),
                         {"behavior": "deny", "message": ask_hook.DENY_MESSAGE, "interrupt": False})
        questions = {"questions": [{"question": "¿Qué base?", "options": [{"label": "SQLite"}]}]}
        result = ask_hook.output("claude", questions, {"answers": {"¿Qué base?": "SQLite"}})
        decision = result["hookSpecificOutput"]["decision"]
        self.assertEqual(decision["behavior"], "allow")
        self.assertEqual(decision["updatedInput"]["answers"], {"¿Qué base?": "SQLite"})
        self.assertEqual(decision["updatedInput"]["questions"], questions["questions"])
        self.assertIsNone(ask_hook.output("codex", questions, {"answers": {}}))
        self.assertIsNone(ask_hook.output("claude", {}, None))

    def test_hook_copies_are_told_apart(self):
        # Cursor's CLI runs Claude's hook file and sets GROK_HOOK_EVENT.
        grok = {"GROK_HOOK_EVENT": "stop"}
        self.assertEqual(report.actual_source("claude", {}, grok), "cursor-cli")
        self.assertEqual(report.actual_source("claude", {}, {}), "claude")
        # The Cursor editor's copy of Claude's file is dropped; its own file is kept.
        self.assertIsNone(report.actual_source("claude", {"cursor_version": "2.1"}, {}))
        self.assertEqual(report.actual_source("cursor", {"cursor_version": "2.1"}, grok), "cursor")
        self.assertEqual(report.actual_source("codex", {}, grok), "codex")
        self.assertEqual(chat_links.link("cursor-cli", "00000000-0000-4000-8000-000000000002"), "")

    def test_copilot_tool_args_are_read(self):
        tool, tool_input = ask_hook.tool_of({"toolName": "shell", "toolArgs": '{"command": "ls"}'})
        self.assertEqual((tool, tool_input), ("shell", {"command": "ls"}))

    def test_pick_window_prefers_console_then_titled_ancestor(self):
        windows = [(1, 10, "otro - Cursor"), (2, 10, "glitch - Cursor"), (3, 20, "Terminal")]
        self.assertEqual(pc_actions.pick_window(windows, [99, 10], 0, ["glitch"]), 2)
        self.assertEqual(pc_actions.pick_window(windows, [10], 3, ["glitch"]), 3)
        self.assertEqual(pc_actions.pick_window(windows, [10], 0, []), 1)
        self.assertEqual(pc_actions.pick_window(windows, [77], 0, ["glitch"]), 0)
        table = {10: (1, "Cursor.exe"), 20: (1, "WindowsTerminal.exe")}
        self.assertEqual(pc_actions.pick_by_app(windows, table, "cursor", ["glitch"]), 2)
        self.assertEqual(pc_actions.pick_by_app(windows, table, "copilot", []), 3)
        self.assertEqual(pc_actions.pick_by_app(windows, table, "codex", ["nada"]), 3)
        self.assertEqual(pc_actions.pick_by_app(windows, {}, "claude", []), 0)
        # The Codex desktop app is ChatGPT.exe and wins over a terminal.
        apps = windows + [(4, 30, "ChatGPT")]
        table[30] = (1, "ChatGPT.exe")
        self.assertEqual(pc_actions.pick_by_app(apps, table, "codex", []), 4)
        # The GitHub Copilot desktop app is github.exe and wins over a terminal.
        apps.append((5, 40, "GitHub Copilot"))
        table[40] = (1, "github.exe")
        self.assertEqual(pc_actions.pick_by_app(apps, table, "copilot", []), 5)
        # Villotty wins over Windows Terminal for an agent's CLI.
        terminals = windows + [(6, 50, "Villotty")]
        table[50] = (1, "Villotty.exe")
        self.assertEqual(pc_actions.pick_by_app(terminals, table, "claude", []), 6)
        self.assertEqual(pc_actions.pick_by_app(terminals, table, "cursor-cli", []), 6)


class LauncherTests(unittest.TestCase):
    ENTRIES = [
        ("IntelliJ IDEA 2026.1.9", "{X}\\JetBrains\\IntelliJ IDEA 2026.1.9\\bin\\idea64.exe"),
        ("IntelliJ IDEA 2026.2.1", "{X}\\JetBrains\\IntelliJ IDEA 2026.2.1\\bin\\idea64.exe"),
        ("IntelliJ IDEA 2026.10.0", "{X}\\JetBrains\\IntelliJ IDEA 2026.10.0\\bin\\idea64.exe"),
        ("ChatGPT", "OpenAI.Codex_2p2nqsd0c76g0!App"),
        ("ChatGPT", "OpenAI.ChatGPT-Desktop_abc!ChatGPT"),
        ("Cursor", "Anysphere.Cursor"),
        ("Cursor Helper", "Anysphere.Cursor.Helper"),
    ]

    def test_newest_version_wins_by_name(self):
        rule = launcher.BY_ID["intellij"]["start"]
        self.assertIn("2026.10.0", launcher.pick_entry(self.ENTRIES, rule))

    def test_match_is_by_name_or_id_and_whole(self):
        self.assertEqual(launcher.pick_entry(self.ENTRIES, launcher.BY_ID["codex"]["start"]),
                         "OpenAI.Codex_2p2nqsd0c76g0!App")
        self.assertEqual(launcher.pick_entry(self.ENTRIES, launcher.BY_ID["cursor"]["start"]), "Anysphere.Cursor")
        self.assertEqual(launcher.pick_entry(self.ENTRIES, launcher.BY_ID["postman"]["start"]), "")

    def test_renamed_apps_are_found_by_id(self):
        # As Get-StartApps listed them on 2026-12-23: Claude's package has a publisher
        # prefix, and Cursor's entry is called "Grok Build".
        entries = [
            ("Claude", "AnthropicPBC.Claude_fnn82j28hfe8t!Claude"),
            ("Grok Bot", "com.anysphere.sand"),
            ("Grok Build", "Anysphere.Cursor"),
        ]
        for app, _, aumid in (("claude", *entries[0]), ("cursor", *entries[2])):
            self.assertEqual(launcher.pick_entry(entries, launcher.BY_ID[app]["start"]), aumid)
        self.assertEqual(launcher.pick_entry([("Claude", "Claude_pzs8sxrjxfjjc!Claude")],
                                             launcher.BY_ID["claude"]["start"]), "Claude_pzs8sxrjxfjjc!Claude")

    def test_open_brings_forward_an_open_app(self):
        windows = [(1, 10, "glitch - Visual Studio Code"), (2, 20, "Postman")]
        table = {10: (1, "Code.exe"), 20: (1, "Postman.exe")}
        with patch.object(pc_actions, "WINDOWS", True), \
                patch.object(pc_actions, "top_windows", return_value=windows), \
                patch.object(pc_actions, "processes", return_value=table), \
                patch.object(pc_actions, "focus", return_value=True) as focus, \
                patch.object(launcher.subprocess, "Popen") as popen:
            self.assertIsNone(launcher.open_app("postman"))
        focus.assert_called_once_with(2)
        popen.assert_not_called()

    def test_open_starts_a_closed_app_from_the_start_menu(self):
        with patch.object(pc_actions, "WINDOWS", True), \
                patch.object(pc_actions, "top_windows", return_value=[]), \
                patch.object(pc_actions, "processes", return_value={}), \
                patch.object(launcher, "start_entries", return_value=self.ENTRIES), \
                patch.object(launcher.threading, "Thread"), \
                patch.object(launcher.subprocess, "Popen") as popen:
            self.assertIsNone(launcher.open_app("intellij"))
            self.assertEqual(launcher.open_app("postman"), "not installed")
        popen.assert_called_once()
        self.assertIn("IntelliJ IDEA 2026.10.0", popen.call_args[0][0][1])

    def test_only_listed_apps_open(self):
        with patch.object(launcher.subprocess, "Popen") as popen:
            self.assertEqual(server.action({"action": "open", "app": "cmd.exe"}), "unknown app")
            self.assertEqual(server.action({"action": "open"}), "unknown app")
        popen.assert_not_called()

    def test_icon_pixels_become_straight_rgba(self):
        # Premultiplied half-transparent blue, then a bitmap with no alpha at all.
        self.assertEqual(icons.to_rgba(bytes([64, 0, 0, 128])), bytes([0, 0, 127, 128]))
        self.assertEqual(icons.to_rgba(bytes([1, 2, 3, 0, 4, 5, 6, 0])), bytes([3, 2, 1, 255, 6, 5, 4, 255]))
        data = icons.png(1, 1, bytes([255, 0, 0, 255]))
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn(b"IEND", data)

    def test_missing_icons_are_read_again_soon_after_startup(self):
        with patch.dict(launcher.ICONS, {}, clear=True):
            waits = launcher.icon_waits()
            self.assertEqual([next(waits) for _ in range(3)], [15, 30, 60])
            for _ in range(10):
                last = next(waits)
            self.assertEqual(last, launcher.ICON_REFRESH)
        full = {app["id"]: ("v", b"png") for app in launcher.APPS}
        with patch.dict(launcher.ICONS, full, clear=True):
            self.assertEqual(next(launcher.icon_waits()), launcher.ICON_REFRESH)

    def test_icons_are_listed_by_version(self):
        with patch.dict(launcher.ICONS, {"claude": ("abc123", b"png")}, clear=True):
            listed = {app["id"]: app["icon"] for app in launcher.listing()}
            self.assertEqual(listed["claude"], "abc123")
            self.assertEqual(listed["docker"], "")
            self.assertEqual(launcher.icon("claude"), b"png")
            self.assertIsNone(launcher.icon("docker"))

    def test_tablet_with_key_sees_the_apps(self):
        self.assertEqual([app["id"] for app in server.view(private=True)["apps"]],
                         [app["id"] for app in launcher.APPS])
        self.assertNotIn("apps", server.view(private=False))


class ChatListTests(unittest.TestCase):
    def setUp(self):
        server.SESSIONS.clear()
        server.ORIGINS.clear()
        server.CUES.clear()

    def cues(self):
        return [cue["type"] for cue in server.view()["cues"]]

    def event(self, name, session, source="claude", **details):
        server.on_event({"source": source, "session": session, "event": name, **details})

    def test_chats_are_listed_most_urgent_first(self):
        self.event("UserPromptSubmit", "a", session_title="Primero", cwd="C:\\p\\glitch")
        self.event("Stop", "a")
        self.event("UserPromptSubmit", "b", source="codex", session_title="Trabajando")
        self.event("UserPromptSubmit", "c", source="grok", session_title="Otro agente")
        chats = server.view(private=True)["chats"]
        self.assertEqual([chat["title"] for chat in chats], ["Otro agente", "Trabajando", "Primero"])
        self.assertEqual([chat["state"] for chat in chats], ["work", "work", "done"])
        # The icon is the launcher app's; an agent without one has none.
        self.assertEqual([chat["app"] for chat in chats], ["", "codex", "claude"])
        self.assertEqual(chats[1]["agent"], "Codex")

    def test_cursor_cli_shows_the_cursor_icon(self):
        self.event("UserPromptSubmit", "a", source="cursor-cli", session_title="En la terminal")
        chats = server.view(private=True)["chats"]
        self.assertEqual(chats[0]["app"], "cursor")
        self.assertEqual(chats[0]["agent"], "Cursor CLI")
        self.assertNotIn("chats", server.view(private=False))

    def test_focus_brings_forward_the_picked_chat(self):
        self.event("UserPromptSubmit", "a", session_title="Uno")
        self.event("UserPromptSubmit", "b", source="cursor", session_title="Dos")
        with patch.object(pc_actions, "focus_session", return_value=True) as focus:
            self.assertIsNone(server.action({"action": "focus", "chat": "claude:a"}))
        self.assertEqual(focus.call_args[0][2], "claude")
        self.assertIn("Uno", focus.call_args[0][1])

    def test_desktop_chats_get_their_link(self):
        sid = "00000000-0000-4000-8000-000000000003"
        self.assertEqual(chat_links.link("codex", sid), f"codex://threads/{sid}")
        self.assertEqual(chat_links.link("cursor", sid), f"cursor://anysphere.cursor-deeplink/agent?id={sid}")
        self.assertEqual(chat_links.link("copilot", sid), f"github-app://sessions/{sid}")
        # A chat in a terminal has no link, nor an id that is not one.
        self.assertEqual(chat_links.link("codex", sid, {"console": 5}), "")
        self.assertEqual(chat_links.link("codex", "x&y=1"), "")
        self.assertEqual(chat_links.link("grok", sid), "")

    def test_claude_link_uses_the_desktop_app_id(self):
        sid = "00000000-0000-4000-8000-000000000003"
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home, "Claude-Data", "claude_x", "claude-code-sessions", "a", "b")
            folder.mkdir(parents=True)
            Path(folder, "local_9e98.json").write_text(json.dumps(
                {"sessionId": "local_9e98", "cliSessionId": sid.upper()}), encoding="utf-8")
            Path(folder, "local_bad.json").write_text(json.dumps(
                {"sessionId": "local_bad&x", "cliSessionId": "otro"}), encoding="utf-8")
            with patch.dict(chat_links.os.environ, {"LOCALAPPDATA": home, "APPDATA": home}), \
                    patch.dict(chat_links._CLAUDE, {"at": 0.0, "ids": {}}):
                self.assertEqual(chat_links.link("claude", sid), "claude://code/continue?session=local_9e98")
                # A CLI chat the app does not know has no link.
                self.assertEqual(chat_links.link("claude", "11111111-2222-3333-4444-555555555555"), "")

    def test_focus_opens_the_chat_link_first(self):
        sid = "00000000-0000-4000-8000-000000000004"
        self.event("UserPromptSubmit", sid, source="codex")
        with patch.object(chat_links, "open_link", return_value=True) as opened, \
                patch.object(server.time, "sleep"), \
                patch.object(pc_actions, "focus_session", return_value=False):
            # The app was closed: the link opens it even though no window is there yet.
            self.assertIsNone(server.action({"action": "focus", "chat": f"codex:{sid}"}))
        opened.assert_called_once_with(f"codex://threads/{sid}")

    def run_from(self, session, agents, **details):
        """A command-line run whose hook descends from these agent processes."""
        self.event("UserPromptSubmit", session, headless=True, origin={"pids": agents, "agents": agents},
                   **details)

    def test_command_line_run_shows_inside_the_chat_that_launched_it(self):
        self.event("UserPromptSubmit", "padre", session_title="Orquesta", origin={"pids": [10, 1], "agents": [10, 1]})
        self.event("UserPromptSubmit", "otro", session_title="Otro", origin={"pids": [20, 1], "agents": [20, 1]})
        self.run_from("hijo", [30, 10, 1], session_title="Subtarea")

        self.assertEqual(server.SESSIONS["claude:hijo"]["launcher"], "claude:padre")
        chats = server.view(private=True)["chats"]
        self.assertEqual([chat["id"] for chat in chats], ["claude:otro", "claude:padre"])
        self.assertEqual(chats[1]["title"], "Orquesta")
        self.assertEqual([(child["title"], child["state"]) for child in chats[1]["children"]],
                         [("Subtarea", "work")])
        # The newest session is the run, but Glitch keeps showing a chat.
        self.assertNotIn("Subtarea", server.view()["title"])
        with patch.object(chat_links, "open_link", return_value=False),                 patch.object(pc_actions, "focus_session", return_value=True) as focus:
            self.assertIsNone(server.action({"action": "focus", "chat": "claude:hijo"}))
        self.assertIn("Orquesta", focus.call_args[0][1])

    def test_a_shared_app_process_is_not_a_launcher(self):
        # Both chats live in one desktop app (pid 1); the run's own launcher is unknown.
        self.event("UserPromptSubmit", "chat", session_title="Chat", origin={"pids": [10, 1], "agents": [10, 1]})
        self.run_from("hijo", [30, 99, 1], session_title="Suelto")

        self.assertEqual(server.SESSIONS["claude:hijo"]["launcher"], "")
        chats = server.view(private=True)["chats"]
        self.assertEqual([chat["title"] for chat in chats], ["Chat", "Suelto"])
        self.assertEqual(chats[1]["agent"], "Claude Code (CLI)")
        with patch.object(chat_links, "open_link") as opened,                 patch.object(pc_actions, "focus_session", return_value=True):
            self.assertIsNone(server.action({"action": "focus", "chat": "claude:hijo"}))
        opened.assert_not_called()

    def test_environment_names_the_launcher_when_processes_do_not(self):
        # Git Bash can leave a dead process in the chain: the ancestors never reach the chat.
        self.event("UserPromptSubmit", "padre", session_title="Orquesta", origin={"pids": [10], "agents": [10]})
        self.event("UserPromptSubmit", "hijo", source="codex", headless=True,
                   launchers=["claude:nadie", "codex:hijo", "claude:padre"],
                   origin={"pids": [30, 31], "agents": [30]})
        self.assertEqual(server.SESSIONS["codex:hijo"]["launcher"], "claude:padre")
        self.assertEqual(len(server.view(private=True)["chats"][0]["children"]), 1)

    def test_run_from_another_chats_shell_is_orchestrated_whatever_its_flags(self):
        self.event("UserPromptSubmit", "padre", session_title="Orquesta")
        # Cursor's CLI with --prompt-file and no -p: only its environment tells.
        self.event("UserPromptSubmit", "hijo", source="cursor-cli", session_title="Sub",
                   launchers=["claude:padre", "cursor-cli:hijo"])
        self.assertTrue(server.SESSIONS["cursor-cli:hijo"]["headless"])
        self.event("Stop", "hijo", source="cursor-cli")
        self.assertEqual(self.cues(), [])

    def test_an_unknown_launcher_in_the_environment_changes_nothing(self):
        self.event("UserPromptSubmit", "solo", source="codex", launchers=["claude:cerrado"])
        self.assertFalse(server.SESSIONS["codex:solo"]["headless"])

    def test_chat_waiting_on_its_runs_keeps_working_and_finishes_quietly(self):
        self.event("UserPromptSubmit", "padre", session_title="Orquesta")
        self.event("UserPromptSubmit", "hijo", source="cursor-cli", launchers=["claude:padre"])
        # The chat ran it in the background and ended its turn.
        self.event("Stop", "padre")
        self.assertEqual(self.cues(), [])
        chats = server.view(private=True)["chats"]
        self.assertEqual((chats[0]["title"], chats[0]["state"], len(chats[0]["children"])), ("Orquesta", "work", 1))
        self.assertTrue(server.view()["title"].startswith("Trabajando"))
        self.event("Stop", "hijo", source="cursor-cli")
        self.assertEqual(server.view(private=True)["chats"][0]["state"], "done")
        self.assertEqual(self.cues(), [])

    def test_chats_at_rest_are_not_listed(self):
        self.event("SessionStart", "nuevo", session_title="Recién abierto")
        self.event("UserPromptSubmit", "viejo", session_title="Viejo")
        self.event("Stop", "viejo")
        server.expire_done(time.time() + server.DONE_TIMEOUT + 1)
        self.event("UserPromptSubmit", "activo", session_title="Activo")
        self.assertEqual([chat["title"] for chat in server.view(private=True)["chats"]], ["Activo"])

    def test_chats_say_how_long_ago_and_runs_how_long_they_work(self):
        server.on_event({"source": "claude", "session": "padre", "event": "UserPromptSubmit",
                         "session_title": "Orquesta"}, at=time.time() - 300)
        server.on_event({"source": "codex", "session": "hijo", "event": "UserPromptSubmit", "project": "api",
                         "launchers": ["claude:padre"]}, at=time.time() - 120)
        server.on_event({"source": "codex", "session": "hijo", "event": "PreToolUse", "tool": "Bash"},
                        at=time.time() - 5)
        server.on_event({"source": "claude", "session": "padre", "event": "Stop"}, at=time.time() - 60)
        chat = server.view(private=True)["chats"][0]
        self.assertAlmostEqual(chat["ago"], 60, delta=2)
        child = chat["children"][0]
        self.assertEqual((child["agent"], child["title"], child["state"]), ("Codex", "api", "work"))
        # Working since its prompt, not since its last tool.
        self.assertAlmostEqual(child["ago"], 120, delta=2)

    def test_finished_run_no_longer_counts_in_its_launcher(self):
        self.event("UserPromptSubmit", "padre", session_title="Orquesta", origin={"pids": [10], "agents": [10]})
        self.run_from("hijo", [30, 10])
        self.event("Stop", "hijo")
        self.assertEqual(server.view(private=True)["chats"][0]["title"], "Orquesta")

    def test_focus_only_accepts_a_listed_chat(self):
        with patch.object(pc_actions, "focus_session") as focus:
            self.assertEqual(server.action({"action": "focus", "chat": "claude:nada"}), "no chat")
            self.assertEqual(server.action({"action": "focus", "chat": ["x"]}), "no chat")
            self.assertEqual(server.action({"action": "focus", "chat": ""}), "no chat")
        focus.assert_not_called()


class TaskManagerTests(unittest.TestCase):
    # explorer (1) started Chrome (10), whose renderers (11, 12) and its own crashpad
    # (13) are its; a terminal (20) runs a shell (21) that started VS Code (30).
    TABLE = {
        1: (0, "explorer.exe"),
        10: (1, "chrome.exe"), 11: (10, "chrome.exe"), 12: (10, "chrome.exe"), 13: (10, "crashpad.exe"),
        20: (1, "WindowsTerminal.exe"), 21: (20, "pwsh.exe"), 30: (21, "Code.exe"), 31: (30, "Code.exe"),
    }
    WINDOWS = [(100, 11, "Google"), (101, 10, "Otra"), (200, 20, "pwsh"), (300, 31, "glitch"), (400, 1, "Escritorio")]

    def test_windows_group_into_their_program(self):
        groups = task_manager.group_apps(self.WINDOWS, self.TABLE, set())
        self.assertEqual(set(groups), {10, 20, 30})
        self.assertEqual(sorted(groups[10]["pids"]), [10, 11, 12, 13])
        self.assertEqual(sorted(groups[10]["hwnds"]), [100, 101])
        # VS Code started from the terminal is its own app, not part of the terminal.
        self.assertEqual(sorted(groups[20]["pids"]), [20, 21])
        self.assertEqual(sorted(groups[30]["pids"]), [30, 31])

    def test_the_desktop_and_this_server_are_never_listed(self):
        groups = task_manager.group_apps(self.WINDOWS, self.TABLE, {21})
        self.assertNotIn(1, groups)
        self.assertNotIn(20, groups)

    def test_programs_without_a_window_are_their_own_app(self):
        # Chrome (40) with no window and its renderer (41); a Windows helper (50); a
        # windowless child of Chrome-with-window (12) is already Chrome's.
        table = {**self.TABLE, 40: (1, "chrome.exe"), 41: (40, "chrome.exe"), 50: (1, "svchost.exe")}
        groups = task_manager.group_apps(self.WINDOWS, table, set(), set(table))
        self.assertEqual(sorted(groups[40]["pids"]), [40, 41])
        self.assertEqual(groups[40]["hwnds"], [])
        self.assertNotIn(50, groups)
        self.assertNotIn(12, groups)
        self.assertNotIn(1, groups)
        # Services are not in the user's session, so they are never offered.
        self.assertNotIn(40, task_manager.group_apps(self.WINDOWS, table, set(), set()))

    def test_cpu_counts_only_the_same_process(self):
        before = {1: (5, 0, 0, ""), 2: (7, 0, 0, "")}
        # Two seconds on 4 CPUs is 8e7; pid 2 was replaced by a new process.
        after = {1: (5, 2e7, 0, ""), 2: (8, 9e7, 0, "")}
        self.assertEqual(task_manager.cpu_percent(before, after, 2.0, 4), 25.0)
        self.assertEqual(task_manager.cpu_percent(before, after, 0, 4), 0.0)

    def test_labels(self):
        with patch.dict(task_manager._LABELS, {"a": "Google Chrome", "b": "WhatsApp.Root", "c": ""}, clear=True):
            self.assertEqual(task_manager.label_for("chatgpt.exe", "x"), "Codex")
            self.assertEqual(task_manager.label_for("chrome.exe", "a"), "Google Chrome")
            self.assertEqual(task_manager.label_for("WhatsApp.Root.exe", "b"), "WhatsApp")
            self.assertEqual(task_manager.label_for("notepad.exe", "c"), "Notepad")

    def close(self, app_id, started=5):
        with patch.object(task_manager, "WINDOWS", True),                 patch.object(pc_actions, "processes", return_value=self.TABLE),                 patch.object(pc_actions, "top_windows", return_value=self.WINDOWS),                 patch.object(task_manager, "protected_pids", return_value=set()),                 patch.object(task_manager, "read_process", return_value=(started, 0, 0, "")),                 patch.object(task_manager, "terminate", return_value=[]) as terminate:
            error = task_manager.close(app_id)
        return error, terminate

    def test_close_ends_the_whole_app_root_first(self):
        error, terminate = self.close("20-5")
        self.assertIsNone(error)
        self.assertEqual(terminate.call_args.args[0][0], 20)
        self.assertEqual(sorted(terminate.call_args.args[0]), [20, 21])

    def test_a_reused_pid_or_unknown_id_is_not_closed(self):
        error, terminate = self.close("10-4")
        self.assertEqual(error, "gone")
        terminate.assert_not_called()
        self.assertEqual(self.close("1-5")[0], "gone")
        self.assertEqual(self.close("explorer")[0], "unknown app")

    def test_server_routes_close(self):
        with patch.object(task_manager, "close", return_value="gone") as close:
            self.assertEqual(server.action({"action": "close", "app": "10-5"}), "gone")
        close.assert_called_once_with("10-5")


class RestartTests(unittest.TestCase):
    """A restart keeps the chats, and applies the events sent while it was down."""

    def setUp(self):
        for store in (server.SESSIONS, server.ENDED_SESSIONS, server.BATTERY, server.CUES, server.ORIGINS):
            store.clear()
        folder = Path(tempfile.mkdtemp())
        patches = [
            patch.object(server, "STATE_FILE", folder / "glitch-state.json"),
            patch.object(server, "PENDING_FILE", folder / "pending-events.jsonl"),
            patch.object(report, "PENDING", folder / "pending-events.jsonl"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def event(self, name, at=None, session="chat"):
        payload = {"source": "claude", "session": session, "event": name, "title": "Claude Code · glitch",
                   "project": "glitch"}
        if at is None:
            server.on_event(payload)
        else:
            report.keep(payload, at)

    def restart(self):
        for store in (server.SESSIONS, server.ENDED_SESSIONS, server.BATTERY, server.CUES, server.ORIGINS):
            store.clear()
        return server.drain_pending(server.load_state())

    def test_chats_and_quota_survive_a_restart(self):
        self.event("UserPromptSubmit", session="uno")
        self.event("UserPromptSubmit", session="dos")
        self.event("Stop", session="dos")
        server.record_battery("claude", {"battery_windows": [{"used_percentage": 70, "window_seconds": 18000}]},
                              time.time())
        server.save_state()
        self.restart()
        self.assertEqual(server.SESSIONS["claude:uno"]["state"], "work")
        self.assertEqual(server.SESSIONS["claude:dos"]["state"], "done")
        self.assertIsInstance(server.SESSIONS["claude:uno"]["retired_generations"], set)
        self.assertEqual(server.current_batteries(time.time())["claude"], "low")

    def test_an_event_sent_while_down_is_applied_in_order(self):
        self.event("UserPromptSubmit")
        server.save_state()
        saved = json.loads(server.STATE_FILE.read_text(encoding="utf-8"))
        server.STATE_FILE.write_text(json.dumps({**saved, "saved_at": time.time() - 10}), encoding="utf-8")
        now = time.time()
        # Written out of order; the chat finished while the bus was down.
        self.event("Stop", at=now - 1)
        self.event("PreToolUse", at=now - 2)
        self.assertEqual(self.restart(), 2)
        self.assertEqual(server.SESSIONS["claude:chat"]["state"], "done")
        self.assertEqual(server.SESSIONS["claude:chat"]["updated"], now - 1)
        self.assertEqual([cue["type"] for cue in server.CUES], ["done"])
        self.assertFalse(server.PENDING_FILE.exists())

    def test_old_or_already_seen_events_are_not_replayed_or_heard(self):
        self.event("UserPromptSubmit")
        server.save_state()
        # The last save was 200 s ago; the chat finished 120 s ago, while the bus was down.
        saved = json.loads(server.STATE_FILE.read_text(encoding="utf-8"))
        server.STATE_FILE.write_text(json.dumps({**saved, "saved_at": time.time() - 200}), encoding="utf-8")
        self.event("Stop", at=time.time() - 120)
        self.restart()
        self.assertEqual(server.SESSIONS["claude:chat"]["state"], "done")
        # Too old to sound.
        self.assertEqual(list(server.CUES), [])
        # From before the last save: the bus already had it.
        self.event("PreToolUse", at=time.time() - 300)
        self.assertEqual(server.drain_pending(time.time() - 200), 0)

    def test_the_hook_keeps_the_event_when_the_bus_is_down(self):
        with patch.object(report.urllib.request, "urlopen", side_effect=OSError("down")):
            report.send({"source": "claude", "event": "Stop"})
        kept = json.loads(server.PENDING_FILE.read_text(encoding="utf-8"))
        self.assertEqual(kept["event"], "Stop")
        self.assertAlmostEqual(kept["at"], time.time(), delta=5)
        with patch.object(report.urllib.request, "urlopen"):
            report.send({"source": "claude", "event": "PreToolUse"})
        self.assertEqual(len(server.PENDING_FILE.read_text(encoding="utf-8").splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
