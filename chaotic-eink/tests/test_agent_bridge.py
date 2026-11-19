# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Agent bridge -> badge semantics (design rule) with a fake core and clock."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
import unittest

from chaotic_eink import config as config_mod
from chaotic_eink.agent_bridge import DONE, NEEDS_INPUT, WORKING, AgentBridge
from chaotic_eink.hooks.agent_hook import build_event

from ._support import PYTHON, REPO


class FakeCore:
    def __init__(self):
        self.statuses = []
        self.badges = []
        self.frame_requests = []
        self.agent_selected = False

    async def set_agent_status(self, event):
        self.statuses.append(event)
        return event

    def set_badge(self, state, provider=""):
        if not self.badges or self.badges[-1] != (state, provider):
            self.badges.append((state, provider))

    def agent_screen_selected(self):
        return self.agent_selected

    def request_frame_update(self, reason):
        self.frame_requests.append(reason)


class Bridge(unittest.TestCase):
    def setUp(self):
        self.now = 1_000_000.0
        self.core = FakeCore()
        self.cfg = {"agent": dict(config_mod.DEFAULTS["agent"])}
        self.bridge = AgentBridge(self.core, config=lambda: self.cfg, clock=lambda: self.now)

    def send(self, name, provider="claude", session="s1", **extra):
        asyncio.run(self.bridge.handle({"provider": provider, "session_id": session, "hook_event_name": name,
                                        "cwd": "/home/deck/proj", **extra}))
        return self.core.badges[-1][0] if self.core.badges else None

    def advance(self, seconds):
        self.now += seconds
        asyncio.run(self.bridge.publish())
        return self.core.badges[-1][0]

    def test_prompt_tools_stop_then_done_expires(self):
        self.assertEqual(self.send("UserPromptSubmit"), WORKING)
        self.assertEqual(self.send("PreToolUse", tool_name="Bash"), WORKING)
        self.assertEqual(self.send("PostToolUse", tool_name="Bash"), WORKING)
        self.assertEqual(self.send("Stop"), DONE)
        self.assertEqual(self.core.badges[-1], (DONE, "Claude"))
        self.assertEqual(self.advance(self.cfg["agent"]["done_badge_sec"] + 1), None)
        self.assertEqual(self.core.statuses[-1]["state"], "idle")

    def test_badge_never_takes_over_the_screen(self):
        self.send("UserPromptSubmit")
        self.send("PreToolUse", tool_name="Read")
        self.assertEqual(self.core.frame_requests, [], "no agent-screen frame unless that screen is selected")
        self.core.agent_selected = True
        self.send("PreToolUse", tool_name="Edit")
        self.assertEqual(self.core.frame_requests, ["agent screen"])

    def test_permission_request_needs_input_even_after_stop(self):
        self.send("UserPromptSubmit")
        self.assertEqual(self.send("PermissionRequest", tool_name="Bash"), NEEDS_INPUT)
        self.assertEqual(self.send("PostToolUse", tool_name="Bash"), WORKING, "granted -> working again")
        self.send("Stop")
        self.assertEqual(self.send("Notification", notification_type="permission_prompt"), NEEDS_INPUT)

    def test_idle_prompt_after_stop_changes_nothing(self):
        self.send("UserPromptSubmit")
        self.send("Stop")
        badges_before = list(self.core.badges)
        self.now += 30
        self.send("Notification", notification_type="idle_prompt")
        self.assertEqual(self.core.badges, badges_before)
        self.assertNotIn(self.core.statuses[-1]["state"], ("running", "calling_tool", "waiting_permission"))

    def test_idle_prompt_without_stop_clears_at_once(self):
        self.send("UserPromptSubmit")
        self.send("PreToolUse", tool_name="Bash")
        self.assertIsNone(self.send("Notification", notification_type="idle_prompt"))

    def test_post_stop_subagent_tools_do_not_reactivate(self):
        self.send("UserPromptSubmit")
        self.send("Stop")
        for _ in range(3):
            self.assertEqual(self.send("PreToolUse", tool_name="Task"), DONE)
        self.assertEqual(self.send("UserPromptSubmit"), WORKING)

    def test_quiet_period_ends(self):
        self.send("UserPromptSubmit")
        self.send("Stop")
        self.now += self.cfg["agent"]["post_stop_quiet_sec"] + 1
        self.assertEqual(self.send("PreToolUse", tool_name="Bash"), WORKING)

    def test_codex_interrupt_clears_immediately(self):
        self.send("UserPromptSubmit", provider="codex")
        self.assertEqual(self.core.badges[-1], (WORKING, "Codex"))
        self.assertIsNone(self.send("Interrupt", provider="codex"))

    def test_stop_failure_needs_input(self):
        self.send("UserPromptSubmit")
        self.assertEqual(self.send("StopFailure"), NEEDS_INPUT)
        self.assertEqual(self.core.statuses[-1]["state"], "failed")

    def test_idle_timeout_clears_a_crashed_session(self):
        self.send("UserPromptSubmit")
        self.assertIsNone(self.advance(self.cfg["agent"]["idle_timeout_sec"] + 1))

    def test_priority_across_sessions(self):
        self.send("UserPromptSubmit", session="a")
        self.send("UserPromptSubmit", provider="codex", session="b")
        self.send("PermissionRequest", session="a")
        self.assertEqual(self.core.badges[-1], (NEEDS_INPUT, "Claude"))
        self.send("SessionEnd", session="a")
        self.assertEqual(self.core.badges[-1], (WORKING, "Codex"))

    def test_tasks_and_stable_updated_at(self):
        self.send("UserPromptSubmit")
        self.send("PreToolUse", tool_name="TodoWrite",
                  tool_input={"todos": [{"content": "write tests", "status": "in_progress"},
                                        {"content": "ship", "status": "pending"}]})
        snapshot = self.core.statuses[-1]
        self.assertEqual([t["label"] for t in snapshot["tasks"]], ["write tests", "ship"])
        self.send("PreToolUse", tool_name="TaskCreate", tool_input={"taskId": "9", "subject": "review"})
        self.assertIn("review", [t["label"] for t in self.core.statuses[-1]["tasks"]])
        stamp = self.core.statuses[-1]["updatedAt"]
        count = len(self.core.statuses)
        self.now += 5
        asyncio.run(self.bridge.publish())
        self.assertEqual(len(self.core.statuses), count, "nothing display-relevant changed: no forward")
        self.assertEqual(self.core.statuses[-1]["updatedAt"], stamp)


class HookEntry(unittest.TestCase):
    def test_event_filtering_keeps_only_needed_fields(self):
        event = build_event("claude", {"session_id": "x", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                                       "tool_input": {"command": "rm -rf secret"}, "cwd": "/p"})
        self.assertNotIn("tool_input", event, "non-task tool input is never forwarded")
        task = build_event("claude", {"hook_event_name": "PreToolUse", "tool_name": "TodoWrite",
                                      "tool_input": {"todos": []}})
        self.assertIn("tool_input", task)

    def test_hook_exits_zero_fast_with_the_daemon_down(self):
        environment = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO), "CHAOTIC_EINK_PORT": "9",
                       "HOME": os.environ.get("HOME", "/tmp")}
        start = time.monotonic()
        proc = subprocess.run([PYTHON, "-B", "-S", "-P", "-m", "chaotic_eink.launcher", "cli", "hook", "claude"],
                              input=json.dumps({"session_id": "s", "hook_event_name": "Stop"}), text=True,
                              capture_output=True, env=environment, timeout=10, cwd="/")
        elapsed = time.monotonic() - start
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertLess(elapsed, 0.6)

    def test_hook_tolerates_garbage(self):
        proc = subprocess.run([PYTHON, "-B", "-S", "-P", "-m", "chaotic_eink.launcher", "cli", "hook", "codex"],
                              input="not json", text=True, capture_output=True, timeout=10, cwd="/",
                              env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO), "CHAOTIC_EINK_PORT": "9"})
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))
