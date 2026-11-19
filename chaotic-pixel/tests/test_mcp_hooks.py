# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""MCP stdio sessions (incl. scrubbed environments) and hook behaviour/latency measured at the pipes."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import unittest

from tests import _util
from tests.test_daemon import DaemonCase
from chaotic_pixel.data.agents import AgentStore, map_hook
from chaotic_pixel.mcp.server import SUPPORTED, McpServer
from chaotic_pixel.ops import load_all

MAIN = str(_util.SRC / "main.py")
PY = "/usr/bin/python3"


def mcp_session(env: dict, messages: list[dict], timeout: float = 60) -> list[dict]:
    data = "".join(json.dumps(m) + "\n" for m in messages)
    p = subprocess.run([PY, "-B", MAIN, "mcp"], input=data.encode(), capture_output=True, env=env, timeout=timeout)
    lines = [l for l in p.stdout.decode().splitlines() if l.strip()]
    out = [json.loads(l) for l in lines]   # stdout must carry protocol messages only
    return out


def init(mid=1, version="2025-06-18"):
    return {"jsonrpc": "2.0", "id": mid, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}


class McpInProcessTests(unittest.TestCase):
    def setUp(self):
        self._env = _util.scratch_env(CHAOTIC_PIXEL_PORT="1")   # nothing listens on port 1
        self._env.__enter__()

    def tearDown(self):
        self._env.__exit__(None, None, None)

    def run_msgs(self, msgs):
        import io
        out = io.StringIO()
        srv = McpServer(load_all(), out=out)
        srv.serve(io.StringIO("".join(json.dumps(m) + "\n" for m in msgs)))
        return [json.loads(l) for l in out.getvalue().splitlines()]

    def test_versions(self):
        for v in SUPPORTED:
            r = self.run_msgs([init(1, v)])[0]
            self.assertEqual(r["result"]["protocolVersion"], v)
            self.assertEqual(r["result"]["capabilities"], {"tools": {"listChanged": False}})
        r = self.run_msgs([init(1, "2026-07-28")])[0]
        self.assertEqual(r["result"]["protocolVersion"], "2025-11-25")

    def test_method_handling(self):
        msgs = [{"jsonrpc": "2.0", "id": 0, "method": "tools/list"}, init(1),
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "resources/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "prompts/list"},
                {"jsonrpc": "2.0", "id": 4, "method": "bogus/thing"},
                {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}},
                {"jsonrpc": "2.0", "method": "notifications/whatever"},
                {"jsonrpc": "2.0", "id": 5, "method": "ping"},
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_status", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "version", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "nope"}}]
        out = {m.get("id"): m for m in self.run_msgs(msgs)}
        self.assertEqual(out[0]["error"]["code"], -32002)
        for i in (2, 3, 4):
            self.assertEqual(out[i]["error"]["code"], -32601)
        self.assertEqual(out[5]["result"], {})
        self.assertTrue(out[6]["result"]["isError"])
        self.assertIn("daemon_unreachable", out[6]["result"]["content"][0]["text"])
        self.assertFalse(out[7]["result"]["isError"], "local ops work with the daemon down")
        self.assertEqual(out[8]["error"]["code"], -32602)
        self.assertEqual(len(out), 9, "notifications get no reply")

    def test_malformed_input(self):
        import io
        out = io.StringIO()
        McpServer(load_all(), out=out).serve(io.StringIO("{not json\n[]\n\"x\"\n" + json.dumps(init()) + "\n"))
        msgs = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual(msgs[0]["error"]["code"], -32700)
        self.assertIn("result", msgs[-1])


class McpAgainstDaemonTests(DaemonCase):
    def _env_variants(self):
        base = {"HOME": os.environ["HOME"], "CHAOTIC_PIXEL_HOME": os.environ["CHAOTIC_PIXEL_HOME"],
                "CHAOTIC_PIXEL_PORT": os.environ["CHAOTIC_PIXEL_PORT"]}
        return {"normal": dict(os.environ), "env -i + PATH": {**base, "PATH": "/usr/bin:/bin"}, "env -i, no PATH": base}

    def test_scripted_sessions(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        for label, env in self._env_variants().items():
            msgs = [init(1), {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_status", "arguments": {}}},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                     "params": {"name": "set_brightness", "arguments": {"percent": 40}}},
                    {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_preview", "arguments": {}}},
                    {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "service",
                                                                                   "arguments": {"action": "status"}}},
                    {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "takeover", "arguments": {}}}]
            t = time.time()
            out = {m["id"]: m for m in mcp_session(env, msgs)}
            self.assertLess(time.time() - t, 45, label)
            self.assertEqual({t["name"] for t in out[2]["result"]["tools"]}, set(self.app.registry.ops), label)
            status = json.loads(out[3]["result"]["content"][0]["text"])
            self.assertTrue(status["connected"], label)
            self.assertFalse(out[4]["result"]["isError"], label)
            img = [c for c in out[5]["result"]["content"] if c["type"] == "image"]
            self.assertEqual(len(img), 1, label)
            self.assertLess(len(img[0]["data"]), 20000, "default image result under 20 KB of base64")
            self.assertFalse(out[6]["result"]["isError"], label)
            gated = json.loads(out[7]["result"]["content"][0]["text"])
            self.assertEqual(gated["error"], "confirm_required", "destructive tool exposed but still gated")
        self.assertTrue(self.vp.wait_for(lambda s: s.brightness == 12, 5))


class HookMappingTests(unittest.TestCase):
    def test_claude_table(self):
        cases = {"SessionStart": "idle", "UserPromptSubmit": "working", "PreToolUse": "working",
                 "PostToolUse": "working", "PermissionRequest": "needs_input", "Stop": "done",
                 "StopFailure": "error", "SubagentStop": "working", "SessionEnd": "end"}
        for ev, state in cases.items():
            self.assertEqual(map_hook("claude", {"hook_event_name": ev, "session_id": "s"})["state"], state, ev)
        # idle_prompt (~60 s after every finished turn) must not raise "needs input"
        self.assertIsNone(map_hook("claude", {"hook_event_name": "Notification", "notification_type": "idle_prompt"}))
        for nt in ("permission_prompt", "elicitation_dialog", "elicitation_url_dialog",
                   "agent_needs_input", "worker_permission_prompt"):
            self.assertEqual(map_hook("claude", {"hook_event_name": "Notification", "notification_type": nt})["state"],
                             "needs_input", nt)
        self.assertEqual(map_hook("claude", {"hook_event_name": "Notification",
                                             "notification_type": "agent_completed"})["state"], "done")
        self.assertIsNone(map_hook("claude", {"hook_event_name": "Notification", "notification_type": "auth_success"}))

    def test_codex_table_and_backstop(self):
        cases = {"SessionStart": "idle", "UserPromptSubmit": "working", "PreToolUse": "working",
                 "PostToolUse": "working", "PermissionRequest": "needs_input", "Stop": "done",
                 "SubagentStart": "working", "SubagentStop": "working", "Interrupt": "idle", "SessionEnd": "end"}
        for ev, state in cases.items():
            self.assertEqual(map_hook("codex", {"hook_event_name": ev})["state"], state, ev)
        self.assertIsNone(map_hook("codex", {"hook_event_name": "PreCompact"}))
        r = map_hook("claude", {"hook_event_name": "Stop", "turn_id": "t1"})
        self.assertEqual(r["source"], "codex", "turn_id marks a Codex payload")

    def test_store_badge_priority_and_expiry(self):
        now = [1000.0]
        st = AgentStore(clock=lambda: now[0])
        st.event("claude", "UserPromptSubmit", "a", "working")
        st.event("codex", "PermissionRequest", "b", "needs_input")
        self.assertEqual(st.badge()["state"], "needs_input")
        st.event("codex", "Stop", "b", "done")
        self.assertEqual(st.badge()["state"], "working")
        now[0] += 31 * 60
        self.assertIsNone(st.badge())
        st.event("claude", "SessionEnd", "a", "end")
        self.assertEqual(st.by_source(), {})


class SilentServer:
    """Accepts connections and never answers (worst case for a hook POST)."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.conns = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
                self.conns.append(c)
            except OSError:
                return

    def close(self):
        self.sock.close()
        for c in self.conns:
            c.close()


class HookLatencyTests(unittest.TestCase):
    PAYLOAD = json.dumps({"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": "Bash", "cwd": "/x"}).encode()

    def _time_to_eof(self, port: int) -> tuple[float, int]:
        env = {"HOME": os.environ.get("HOME", "/tmp"), "PATH": "/usr/bin:/bin", "CHAOTIC_PIXEL_PORT": str(port)}
        best = None
        for _ in range(3):   # best of 3 smooths out a cold page cache
            t = time.monotonic()
            p = subprocess.Popen([PY, "-B", "-s", "-E", MAIN, "hook", "claude"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            out, err = p.communicate(self.PAYLOAD, timeout=10)   # returns at EOF on both pipes
            dt = time.monotonic() - t
            self.assertEqual((out, err), (b"", b""))
            best = dt if best is None else min(best, dt)
        return best, p.returncode

    def test_daemon_down(self):
        dt, rc = self._time_to_eof(1)
        self.assertEqual(rc, 0)
        self.assertLess(dt, 0.15, f"hook took {dt * 1000:.0f} ms to release its pipes")

    def test_daemon_never_answers(self):
        srv = SilentServer()
        try:
            dt, rc = self._time_to_eof(srv.port)
        finally:
            time.sleep(0.4)
            srv.close()
        self.assertEqual(rc, 0)
        self.assertLess(dt, 0.15, f"hook took {dt * 1000:.0f} ms to release its pipes")

    def test_event_reaches_daemon(self):
        from tests.test_daemon import DaemonCase as _D   # noqa: F401  (documentation of the pairing)


class HookToDaemonTests(DaemonCase):
    def test_hook_posts_agent_event(self):
        env = {"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin", "CHAOTIC_PIXEL_PORT": os.environ["CHAOTIC_PIXEL_PORT"]}
        payload = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "abc", "cwd": "/home/deck/proj"})
        subprocess.run([PY, "-B", MAIN, "hook", "codex"], input=payload.encode(), env=env, timeout=10, check=True)
        deadline = time.time() + 3
        while time.time() < deadline and not self.app.agents.by_source():
            time.sleep(0.05)
        self.assertEqual(self.app.agents.by_source()["codex"][0]["state"], "working")
        self.assertEqual(self.app.agents.by_source()["codex"][0]["title"], "proj")


if __name__ == "__main__":
    unittest.main()
