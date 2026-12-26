"""Runs without a keyboard: python -m unittest"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import agent_status as a

MINUTE = 60 * a.SECOND
T0 = 1_000 * MINUTE


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        names = {"XDG_RUNTIME_DIR": folder.name, "LOCALAPPDATA": folder.name}
        patch = mock.patch.dict(os.environ, names)
        patch.start()
        self.addCleanup(patch.stop)
        self.sent = []

    def event(self, name, at=0, session="s1", client="claude", **fields):
        payload = {"hook_event_name": name, "session_id": session, **fields}
        a.handle_event(payload, client, T0 + at, send=lambda *values: self.sent.append(values))

    def assertShown(self, state, working=0, waiting=0):
        self.assertEqual(self.sent[-1][:3], (state, working, waiting))


class SingleSession(Base):
    def test_normal_turn(self):
        self.event("UserPromptSubmit", 1)
        self.assertShown(a.WORKING, 1)
        self.event("PermissionRequest", 2, tool_name="Bash")
        self.assertShown(a.WAITING, 0, 1)
        self.event("PostToolUse", 3)
        self.assertShown(a.WORKING, 1)
        self.event("Stop", 4)
        self.assertShown(a.DONE)
        self.event("SessionEnd", 5)
        self.assertShown(a.IDLE)

    def test_failed_command_clears_waiting(self):
        self.event("PermissionRequest", 1)
        self.event("PostToolUseFailure", 2)
        self.assertShown(a.WORKING, 1)

    def test_denied_command_clears_waiting(self):
        self.event("PermissionRequest", 1)
        self.event("PostToolBatch", 2)
        self.assertShown(a.WORKING, 1)

    def test_unchanged_status_is_not_sent_again_at_once(self):
        self.event("UserPromptSubmit", 0)
        self.event("PostToolUse", 9 * a.SECOND)
        self.assertEqual(len(self.sent), 1)
        self.event("PostToolUse", 10 * a.SECOND)
        self.assertEqual(len(self.sent), 2)

    def test_failed_send_is_repeated(self):
        def fail(*values):
            raise OSError

        payload = {"hook_event_name": "UserPromptSubmit", "session_id": "s1"}
        with self.assertRaises(OSError):
            a.handle_event(payload, "claude", T0, send=fail)
        self.event("PostToolUse", 1)
        self.assertShown(a.WORKING, 1)

    def test_interrupt_is_idle_and_late_events_stay_ignored(self):
        self.event("UserPromptSubmit", 1)
        self.event("Interrupt", 2)
        self.assertShown(a.IDLE)
        self.event("PostToolUse", 3)
        self.assertShown(a.IDLE)
        self.event("UserPromptSubmit", 4)
        self.assertShown(a.WORKING, 1)

    def test_questions_wait_but_other_tools_do_not(self):
        self.event("UserPromptSubmit", 1)
        self.event("PreToolUse", 2, tool_name="Bash")
        self.assertShown(a.WORKING, 1)
        self.event("PreToolUse", 3, tool_name="AskUserQuestion")
        self.assertShown(a.WAITING, 0, 1)

    def test_notifications(self):
        self.event("Stop", 1)
        self.event("Notification", 2, notification_type="idle_prompt")
        self.assertShown(a.DONE)
        self.event("UserPromptSubmit", 3)
        self.event("Notification", 4, notification_type="elicitation_dialog")
        self.assertShown(a.WAITING, 0, 1)
        self.event("ElicitationResult", 5)
        self.assertShown(a.WORKING, 1)

    def test_older_event_does_not_overwrite_newer(self):
        self.event("UserPromptSubmit", 1)
        self.event("Stop", 5)
        self.event("PostToolUse", 4)
        self.assertShown(a.DONE)
        self.event("UserPromptSubmit", 7)
        self.event("Stop", 6)
        self.assertShown(a.WORKING, 1)

    def test_stop_failure_and_unknown_events(self):
        self.event("StopFailure", 1)
        self.assertShown(a.DONE)
        self.event("SomethingNew", 2)
        self.assertEqual(len(self.sent), 1)


class Subagents(Base):
    def test_finished_subagent_does_not_finish_session(self):
        self.event("UserPromptSubmit", 1)
        self.event("SubagentStop", 2, agent_id="x")
        self.assertShown(a.WORKING, 1)

    def test_only_the_waiting_subagent_clears_its_question(self):
        self.event("UserPromptSubmit", 1)
        self.event("PermissionRequest", 2, agent_id="x")
        self.event("Notification", 3, notification_type="permission_prompt")
        self.event("PostToolUse", 4, agent_id="y")
        self.assertShown(a.WAITING, 0, 1)
        self.event("PostToolUse", 5, agent_id="x")
        self.assertShown(a.WORKING, 1)

    def test_parallel_events_in_wrong_order(self):
        self.event("UserPromptSubmit", 1)
        self.event("PostToolUse", 3, agent_id="y")
        self.event("PermissionRequest", 2, agent_id="x")
        self.assertShown(a.WAITING, 0, 1)

    def test_does_not_revive_finished_session(self):
        self.event("Stop", 1)
        self.event("PostToolUse", 2, agent_id="x")
        self.assertShown(a.DONE)

    def test_background_subagent_keeps_working_but_shell_does_not(self):
        self.event("UserPromptSubmit", 1)
        self.event("Stop", 2, background_tasks=[{"type": "subagent", "status": "running"}])
        self.assertShown(a.WORKING, 1)
        self.event("Stop", 3, background_tasks=[{"type": "shell", "status": "running"}])
        self.assertShown(a.DONE)


class SeveralSessions(Base):
    def test_counts_and_priority(self):
        for number, session in enumerate("abc"):
            self.event("UserPromptSubmit", number, session)
        self.assertShown(a.WORKING, 3)
        self.event("PermissionRequest", 4, "b")
        self.assertShown(a.WAITING, 2, 1)
        self.event("Stop", 5, "b")
        self.assertShown(a.WORKING, 2)
        self.event("Stop", 6, "a")
        self.event("Stop", 7, "c")
        self.assertShown(a.DONE)

    def test_same_id_from_two_clients(self):
        self.event("UserPromptSubmit", 1)
        self.event("UserPromptSubmit", 2, client="codex")
        self.assertEqual(self.sent[-1], (a.WORKING, 2, 0, 1))

    def test_expiry(self):
        self.event("UserPromptSubmit", 0, "crashed")
        self.event("UserPromptSubmit", 59 * MINUTE, "b")
        self.assertShown(a.WORKING, 2)
        self.event("Stop", 60 * MINUTE, "b")
        self.assertShown(a.DONE)
        self.event("SessionEnd", 65 * MINUTE, "c")
        self.assertShown(a.IDLE)


class Files(Base):
    def test_no_private_data_is_stored(self):
        self.event("PermissionRequest", 1, "secret-id", agent_id="secret-agent",
                   tool_name="Bash", tool_input={"command": "secret"}, cwd="/secret", prompt="secret")
        names_and_contents = "".join(
            path.name + path.read_text() for path in (self.folder / "agent-status").iterdir())
        self.assertNotIn("secret", names_and_contents)
        self.assertNotIn("Bash", names_and_contents)

    def test_broken_file_is_removed(self):
        self.event("UserPromptSubmit", 1)
        broken = self.folder / "agent-status" / "broken.json"
        for text in ("{", "[]", "null", '{"phase": "done"}'):
            broken.write_text(text)
            self.event("PostToolUse", 2)
            self.assertFalse(broken.exists())
        self.assertShown(a.WORKING, 1)

    def test_pause_keeps_tracking(self):
        self.event("UserPromptSubmit", 1)
        (a.state_dir() / "paused").touch()
        self.event("Stop", 2)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(a.summarize(a.load_sessions(a.state_dir(), T0).values(), T0)[0], a.DONE)

    def test_report(self):
        report = a.build_report(a.WAITING, 2, 1, 1)
        self.assertEqual(len(report), 32)
        self.assertEqual(report[:7], bytes([0x63, 1, 2, 2, 1, 1, 0]))


class Configuration(Base):
    def test_every_configured_event_is_handled(self):
        samples = {"PreToolUse": {"tool_name": "AskUserQuestion"},
                   "Notification": {"notification_type": "permission_prompt"},
                   "SubagentStop": {"agent_id": "x"}}
        for name in ("claude-hooks.json", "codex-hooks.json"):
            path = Path(a.__file__).with_name(name)
            if not path.exists():
                continue  # only one of them is copied to the Windows PC
            for event in json.loads(path.read_text())["hooks"]:
                with self.subTest(file=name, event=event):
                    payload = {"hook_event_name": event, **samples.get(event, {})}
                    self.assertIsNotNone(a.action_for(payload))

    def test_codex_turn(self):
        self.event("UserPromptSubmit", 1, client="codex")
        self.event("PermissionRequest", 2, client="codex", tool_name="Bash")
        self.assertEqual(self.sent[-1], (a.WAITING, 0, 1, 1))
        self.event("PostToolUse", 3, client="codex", tool_name="Bash")
        self.event("Stop", 4, client="codex")
        self.assertEqual(self.sent[-1], (a.DONE, 0, 0, 1))


class HookProcess(Base):
    """Real processes; paused, so nothing reaches a connected keyboard."""

    def hook(self, text, *arguments):
        command = [sys.executable, a.__file__, "hook", *arguments]
        result = subprocess.run(command, input=text.encode(), capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_silent_with_bad_input(self):
        (a.state_dir() / "paused").touch()
        for text in ("", "{", "[]", "null", "{}"):
            self.hook(text, "--client", "claude")
        self.hook("{}")
        self.hook("{}", "--client", "unknown")

    def test_parallel_processes_lose_nothing(self):
        (a.state_dir() / "paused").touch()

        def prompt(number):
            event = {"hook_event_name": "UserPromptSubmit", "session_id": f"s{number}"}
            self.hook(json.dumps(event), "--client", "claude")

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(prompt, range(24)))
        now = a.time.time_ns()
        sessions = a.load_sessions(a.state_dir(), now)
        self.assertEqual(a.summarize(sessions.values(), now), (a.WORKING, 24, 0))


if __name__ == "__main__":
    unittest.main()
