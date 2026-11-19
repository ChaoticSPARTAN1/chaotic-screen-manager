# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""MCP server: coverage rules and real stdio sessions."""
from __future__ import annotations

import argparse
import ast
import http.server
import json
import os
import queue
import subprocess
import threading
import time
import unittest
from pathlib import Path

from chaotic_eink import contracts, mcp_tools
from chaotic_eink.cli import build_parser
from chaotic_eink.daemon import CHAOTIC_RPC, UPSTREAM_EXTRA_RPC

from ._support import REPO, DaemonHarness, daemon_prefix, free_port, needs_site, write_exe

ALL_RPCS = set(mcp_tools.STOCK_RPCS) | set(UPSTREAM_EXTRA_RPC) | set(CHAOTIC_RPC)


class Coverage(unittest.TestCase):
    def test_rule1_every_rpc_has_exactly_one_primary(self):
        primaries: dict[str, list] = {}
        for tool in mcp_tools.TOOLS.values():
            for target, role in tool.targets:
                if role == "primary" and not target.startswith("cli:"):
                    primaries.setdefault(target, []).append(tool.name)
        for rpc in sorted(ALL_RPCS):
            with self.subTest(rpc=rpc):
                self.assertEqual(len(primaries.get(rpc, [])), 1, primaries.get(rpc))
        self.assertEqual(set(primaries) - ALL_RPCS, set(), "primaries for unknown RPCs")

    def test_rule2_every_public_core_coroutine_is_whitelisted(self):
        public = contracts.public_core_coroutines(contracts.parse(REPO / "upstream/main.py"))
        missing = public - ALL_RPCS - set(mcp_tools.EXCLUDED_CORE_METHODS)
        self.assertEqual(missing, set())

    def test_rule3_every_cli_command_and_flag_is_covered(self):
        parser = build_parser()
        sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        seen = set()
        for name, subparser in sub.choices.items():
            seen.add(name)
            for action in subparser._actions:
                for flag in action.option_strings:
                    if flag.startswith("--") and flag not in ("--help", "--job-id", "--json"):
                        key = f"{name} {flag}"
                        if key in mcp_tools.CLI_COVERAGE:
                            seen.add(key)
        for name in sub.choices:
            self.assertIn(name, mcp_tools.CLI_COVERAGE, f"CLI command {name} not covered")
        for key, target in mcp_tools.CLI_COVERAGE.items():
            if not target.startswith("EXCLUDED"):
                tool, _, param = target.partition(".")
                self.assertIn(tool, mcp_tools.TOOLS, key)
                if param:
                    self.assertIn(param, mcp_tools.TOOLS[tool].schema()["properties"], key)
        flags_with_behaviour = {f"{n} {f}" for n, p in sub.choices.items() for a in p._actions
                                for f in a.option_strings if f.startswith("--") and f not in
                                ("--help", "--job-id", "--json", "--lines", "--since", "--wait", "--limit",
                                 "--output", "--section", "--query", "--offset", "--minutes", "--items", "--title",
                                 "--body", "--interval", "--in-game", "--min-gap", "--staging", "--codex-bin",
                                 "--claude", "--codex", "--permissions")}
        self.assertEqual(flags_with_behaviour - set(mcp_tools.CLI_COVERAGE), set())

    def test_rule4_tools_modules_reached_by_exactly_one_cli_handler(self):
        tree = ast.parse((REPO / "chaotic_eink/cli.py").read_text())
        for module in (REPO / "chaotic_eink/tools").glob("*.py"):
            if "def main(" not in module.read_text():
                continue
            users = [f.name for f in tree.body if isinstance(f, ast.FunctionDef) and module.stem in ast.unparse(f)]
            self.assertEqual(len(users), 1, (module.stem, users))

    def test_rule5_annotations_and_wait_param(self):
        for tool in mcp_tools.TOOLS.values():
            with self.subTest(tool=tool.name):
                self.assertEqual(set(tool.annotations), {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"})
                for param in tool.schema()["properties"]:
                    if "wait" in param:
                        self.assertEqual(param, "wait_sec")

    def test_rule7_send_path_tools_are_jobs(self):
        reaching = contracts.send_path_methods(contracts.parse(REPO / "upstream/main.py")) & ALL_RPCS
        self.assertTrue(reaching <= mcp_tools.SEND_PATH_RPCS, reaching - mcp_tools.SEND_PATH_RPCS)
        for tool in mcp_tools.TOOLS.values():
            for target, _role in tool.targets:
                if target in mcp_tools.SEND_PATH_RPCS:
                    self.assertTrue(tool.job, f"{tool.name} maps to {target} but is not job-backed")

    def test_rule8_schema_size_and_name_length(self):
        largest = max(mcp_tools.TOOLS.values(), key=lambda t: len(json.dumps(t.schema())))
        for tool in mcp_tools.TOOLS.values():
            self.assertLess(len(json.dumps(tool.schema())), 4096, tool.name)
            self.assertLessEqual(len(f"mcp__chaotic-eink__{tool.name}"), 64, tool.name)
        self.assertLess(len(json.dumps(largest.schema())), 4096)

    def test_destructive_class_matches_the_plan(self):
        for name in ("eink_handoff", "eink_service", "eink_disconnect", "eink_set_power", "eink_assets_delete",
                     "eink_photo_exclude", "eink_upstream_adopt", "eink_hooks_install", "eink_hooks_uninstall",
                     "eink_steam_shortcut", "eink_agent_clear", "eink_rpc", "eink_job_start", "eink_doctor"):
            self.assertTrue(mcp_tools.TOOLS[name].annotations["destructiveHint"], name)
        for name in ("eink_status", "eink_preview", "eink_last_frame", "eink_decky_preflight", "eink_health"):
            self.assertTrue(mcp_tools.TOOLS[name].annotations["readOnlyHint"], name)


class McpSession:
    def __init__(self, argv, environment):
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, env=environment, cwd="/")
        self.inbox: "queue.Queue[dict]" = queue.Queue()
        self.next_id = 1
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            if line.strip():
                self.inbox.put(json.loads(line))

    def send(self, method, params=None, *, notify=False, request_id=None):
        message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            request_id = request_id if request_id is not None else self.next_id
            self.next_id += 1
            message["id"] = request_id
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        return request_id

    def wait(self, request_id, timeout=120.0):
        deadline = time.monotonic() + timeout
        stash = []
        try:
            while time.monotonic() < deadline:
                try:
                    message = self.inbox.get(timeout=0.2)
                except queue.Empty:
                    continue
                if message.get("id") == request_id:
                    return message
                stash.append(message)
            raise TimeoutError(f"no reply to {request_id}")
        finally:
            for message in stash:
                self.inbox.put(message)

    def call(self, name, arguments=None, timeout=120.0):
        return self.wait(self.send("tools/call", {"name": name, "arguments": arguments or {}}), timeout)["result"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=20)


@needs_site
class StdioSessions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prefix = daemon_prefix("mcp")
        cls.d = DaemonHarness(cls.prefix, transfer_sec=0.0).start()

    @classmethod
    def tearDownClass(cls):
        cls.d.stop()
        import shutil
        shutil.rmtree(cls.prefix, ignore_errors=True)

    def session(self, extra=None, *, clean_env=False):
        if clean_env:
            environment = {"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin", "USER": "deck"}
        else:
            environment = {k: v for k, v in os.environ.items() if not k.startswith("CHAOTIC_EINK")}
        environment.update({"CHAOTIC_EINK_HOME": str(self.prefix), "CHAOTIC_EINK_PORT": str(self.d.port), **(extra or {})})
        return McpSession([str(self.prefix / "bin/chaotic-eink-mcp")], environment)

    def test_initialize_list_and_calls(self):
        s = self.session()
        try:
            for version in ("2025-11-25", "2025-06-18", "1999-01-01"):
                reply = s.wait(s.send("initialize", {"protocolVersion": version, "capabilities": {}}))
                self.assertEqual(reply["result"]["protocolVersion"], version if version != "1999-01-01" else "2025-06-18")
            s.send("notifications/initialized", notify=True)
            tools = s.wait(s.send("tools/list"))["result"]["tools"]
            self.assertEqual({t["name"] for t in tools}, set(mcp_tools.TOOLS))
            status = s.call("eink_status")
            self.assertFalse(status["isError"])
            self.assertTrue(json.loads(status["content"][0]["text"])["connected"])
            shown = s.call("eink_show", {"screen": "clock"})
            self.assertEqual(json.loads(shown["content"][0]["text"])["state"], "done")
            preview = s.call("eink_preview", {"target": "dashboard"})
            self.assertEqual(preview["content"][1]["type"], "image")
            self.assertEqual(preview["content"][1]["mimeType"], "image/png")
            connect = s.call("eink_connect", {})
            self.assertFalse(connect["isError"], connect)
            module = s.call("eink_set_module_data", {"module": "P6", "data": {"title": "x"}})
            self.assertFalse(module["isError"], module)
            bad = s.call("eink_show", {"screen": "nope"})
            self.assertTrue(bad["isError"])
            refresh = s.call("eink_set_refresh", {"mode": "fast"})
            self.assertEqual(json.loads(refresh["content"][0]["text"])["mode"], "fast")
            s.call("eink_set_refresh", {"mode": "scheduled"})
        finally:
            s.close()

    def test_rule6_read_only_defaults_stay_small(self):
        s = self.session()
        try:
            for tool in mcp_tools.TOOLS.values():
                if not tool.annotations["readOnlyHint"] or tool.required or tool.name in ("eink_wait", "eink_upstream_diff"):
                    continue
                with self.subTest(tool=tool.name):
                    result = s.call(tool.name, {}, timeout=60)
                    text = "".join(c.get("text", "") for c in result["content"] if c["type"] == "text")
                    self.assertLess(len(text), 64_000, tool.name)
        finally:
            s.close()

    def test_daemon_down_is_an_error_with_a_pointer(self):
        s = self.session({"CHAOTIC_EINK_PORT": "9"})
        try:
            result = s.call("eink_status")
            self.assertTrue(result["isError"])
            self.assertIn("eink_doctor", result["content"][0]["text"])
        finally:
            s.close()

    def test_env_minus_i_session_with_fake_systemd(self):
        fakebin = self.prefix / "fakebin"
        log = self.prefix / "systemd-run.log"
        write_exe(fakebin / "systemctl", "#!/bin/sh\necho ActiveState=inactive\necho LoadState=loaded\nexit 0\n")
        write_exe(fakebin / "systemd-run", f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {log}\nexit 0\n")
        s = self.session({"PATH": f"{fakebin}:/usr/bin:/bin"}, clean_env=True)
        try:
            service = s.call("eink_service", {"action": "status"})
            self.assertFalse(service["isError"], service)
            status = s.call("eink_handoff", {"owner": "status"})
            self.assertFalse(status["isError"], status)
            pending = s.call("eink_handoff", {"owner": "chaotic", "wait_sec": 1})
            body = json.loads(pending["content"][0]["text"])
            self.assertTrue(body.get("pending"), body)
            argv = log.read_text().splitlines()
            self.assertIn(str(self.prefix / "bin/chaotic-eink"), argv, "absolute wrapper path")
            self.assertIn("--job-id", argv)
            self.assertEqual(argv[argv.index("--job-id") - 2:argv.index("--job-id")], ["handoff", "chaotic"])
        finally:
            s.close()

    def test_local_doctor_flag_returns_pending_not_blocking(self):
        fakebin = self.prefix / "fakebin2"
        write_exe(fakebin / "systemd-run", "#!/bin/sh\nexit 0\n")
        s = self.session({"PATH": f"{fakebin}:/usr/bin:/bin"})
        try:
            start = time.monotonic()
            result = s.call("eink_doctor", {"fix": True, "wait_sec": 1})
            self.assertTrue(json.loads(result["content"][0]["text"])["pending"])
            self.assertLess(time.monotonic() - start, 10)
            check = s.call("eink_upstream_check", {"wait_sec": 0})
            self.assertTrue(json.loads(check["content"][0]["text"])["pending"])
        finally:
            s.close()


class SlowDaemon(http.server.BaseHTTPRequestHandler):
    jobs: dict = {}

    def log_message(self, *args):
        pass

    def do_POST(self):
        method = self.path.rsplit("/", 1)[-1]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if method == "chaotic_job_start":
            SlowDaemon.jobs.setdefault("starts", 0)
            SlowDaemon.jobs["starts"] += 1
            result = {"job_id": "slow1", "deduplicated": SlowDaemon.jobs["starts"] > 1}
        elif method == "chaotic_job_status":
            wait = min(float(body["args"][1]), 5)
            time.sleep(wait)
            result = {"state": "done" if SlowDaemon.jobs.get("finish") else "running", "result": True,
                      "progress": 42}
        else:
            result = {"connected": True}
        data = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class PendingAndCancel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", cls.port), SlowDaemon)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def session(self):
        environment = {"PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"], "PYTHONPATH": str(REPO),
                       "CHAOTIC_EINK_PORT": str(self.port)}
        return McpSession(["/usr/bin/python3", "-B", "-S", "-P", "-m", "chaotic_eink.launcher", "mcp"], environment)

    def test_long_call_returns_pending_and_ping_is_answered_meanwhile(self):
        SlowDaemon.jobs.clear()
        s = self.session()
        try:
            start = time.monotonic()
            call_id = s.send("tools/call", {"name": "eink_refresh", "arguments": {"wait_sec": 3}})
            ping = s.wait(s.send("ping"), timeout=2)
            self.assertEqual(ping["result"], {})
            self.assertLess(time.monotonic() - start, 2, "ping answered while the call runs")
            result = json.loads(s.wait(call_id, timeout=30)["result"]["content"][0]["text"])
            self.assertTrue(result["pending"])
            self.assertEqual(result["job_id"], "slow1")
            elapsed = time.monotonic() - start
            self.assertGreaterEqual(elapsed, 2.5)
            self.assertLess(elapsed, 12)
            again = json.loads(s.call("eink_refresh", {"wait_sec": 0})["content"][0]["text"])
            self.assertEqual(again["job_id"], "slow1")
            SlowDaemon.jobs["finish"] = True
            done = json.loads(s.call("eink_wait", {"job_id": "slow1", "wait_sec": 10})["content"][0]["text"])
            self.assertEqual(done["state"], "done")
        finally:
            s.close()

    def test_cancelled_request_gets_no_response(self):
        SlowDaemon.jobs.clear()
        s = self.session()
        try:
            call_id = s.send("tools/call", {"name": "eink_refresh", "arguments": {"wait_sec": 2}}, request_id=99)
            s.send("notifications/cancelled", {"requestId": 99}, notify=True)
            with self.assertRaises(TimeoutError):
                s.wait(call_id, timeout=5)
            self.assertEqual(s.wait(s.send("ping"))["result"], {})
        finally:
            s.close()
