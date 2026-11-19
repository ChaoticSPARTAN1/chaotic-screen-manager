# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""register / hooks on scratch copies of the shared files (never the real ones)."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path

from chaotic_eink import agentcfg, tomledit

from ._support import env, write_exe

# Synthetic fixtures shaped like real agent config files (foreign keys, a node_repl server with
# an env sub-table carrying CODEX_CLI_PATH, a trusted project).  The tests used to copy the
# real ~/.claude/settings.json and ~/.codex/config.toml, which made them depend on live
# state (they broke once Chaotic was registered for real) and copied private config into
# /tmp.  Never read the real files here.
FIXTURE_CLAUDE_SETTINGS = """{
  "model": "opus",
  "theme": "dark",
  "agentPushNotifEnabled": true
}
"""
FIXTURE_CODEX_CONFIG = """model = "gpt-5"
model_reasoning_effort = "high"

[mcp_servers.node_repl]
command = "node"
args = ["/opt/node_repl/server.mjs"]

[mcp_servers.node_repl.env]
NODE_REPL_TRUSTED_SERVICES = '{"browser":"/opt/browser/browser-service.mjs"}'
CODEX_CLI_PATH = "/opt/chatgpt/resources/codex"

[projects."/home/deck/Documents/Codex/example"]
trust_level = "trusted"
"""


class Scratch:
    """CLAUDE_CONFIG_DIR / CODEX_HOME scratch dirs seeded with synthetic fixtures."""

    def __enter__(self):
        self.root = Path(tempfile.mkdtemp(prefix="agentcfg-"))
        self.claude = self.root / "claude"
        self.codex = self.root / "codex"
        self.claude.mkdir()
        self.codex.mkdir()
        (self.claude / "settings.json").write_text(FIXTURE_CLAUDE_SETTINGS)
        (self.claude / ".claude.json").write_text(json.dumps({"numStartups": 3, "mcpServers": {"other": {"command": "x"}}}))
        (self.codex / "config.toml").write_text(FIXTURE_CODEX_CONFIG)
        fake_claude = write_exe(self.root / "bin/claude", f"""#!/usr/bin/env python3
import json, os, sys
path = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], ".claude.json")
data = json.load(open(path))
args = sys.argv[1:]
if args[:2] == ["mcp", "add"]:
    name = args[4]; cmd = args[args.index("--") + 1]
    data.setdefault("mcpServers", {{}})[name] = {{"type": "stdio", "command": cmd, "args": [], "env": {{}}}}
elif args[:2] == ["mcp", "remove"]:
    data.get("mcpServers", {{}}).pop(args[-1], None)
json.dump(data, open(path, "w"), indent=2)
""")
        self._env = env(CLAUDE_CONFIG_DIR=str(self.claude), CODEX_HOME=str(self.codex),
                        CHAOTIC_EINK_CLAUDE_BIN=str(fake_claude), CHAOTIC_EINK_CODEX_BIN=str(self.root / "bin/nocodex"),
                        CHAOTIC_EINK_HOME=str(self.root / "home"))
        self._env.__enter__()
        return self

    def __exit__(self, *exc):
        self._env.__exit__(*exc)
        shutil.rmtree(self.root, ignore_errors=True)

    def settings(self) -> dict:
        return json.loads((self.claude / "settings.json").read_text())

    def codex_config(self) -> dict:
        return tomllib.loads((self.codex / "config.toml").read_text())


class Register(unittest.TestCase):
    def test_dry_run_writes_nothing_and_prints_a_diff(self):
        with Scratch() as s:
            before = {p: p.read_bytes() for p in (s.claude / "settings.json", s.claude / ".claude.json", s.codex / "config.toml")}
            changes = agentcfg.register_claude(level="full", dry_run=True) + agentcfg.register_codex(level="full", dry_run=True)
            self.assertTrue(all(c.diff for c in changes))
            self.assertFalse(any(c.written for c in changes))
            self.assertEqual({p: p.read_bytes() for p in before}, before)
            self.assertFalse(list(s.claude.glob("*.chaotic-eink-bak-*")))

    def test_full_register_adds_only_ours_and_is_idempotent(self):
        with Scratch() as s:
            settings_before, codex_before = s.settings(), s.codex_config()
            agentcfg.register_claude(level="full", dry_run=False)
            agentcfg.register_codex(level="full", dry_run=False, use_cli=False)
            settings_after, codex_after = s.settings(), s.codex_config()
            self.assertIn(agentcfg.ALLOW_RULE, settings_after["permissions"]["allow"])
            self.assertEqual(agentcfg.strip_claude_settings(json.loads(json.dumps(settings_after))),
                             agentcfg.strip_claude_settings(settings_before))
            table = codex_after["mcp_servers"]["chaotic-eink"]
            self.assertEqual(table["default_tools_approval_mode"], "approve")
            self.assertEqual(table["tool_timeout_sec"], 300)
            self.assertEqual(sorted(table["env"]), ["DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"])
            self.assertEqual(agentcfg.strip_codex_config(codex_after), agentcfg.strip_codex_config(codex_before))
            self.assertTrue(list(s.claude.glob("settings.json.chaotic-eink-bak-*")), "snapshot before write")
            second = agentcfg.register_claude(level="full", dry_run=True) + agentcfg.register_codex(level="full", dry_run=True)
            self.assertEqual([c.diff for c in second if c.path.name != ".claude.json"], ["", ""], "idempotent")
            self.assertEqual(agentcfg.mcp_status()["codex"]["permission_level"], "full")
            self.assertEqual(agentcfg.mcp_status()["claude"]["permission_level"], "full")

    def test_three_permission_levels_round_trip(self):
        with Scratch() as s:
            baseline_settings, baseline_codex = s.settings(), s.codex_config()
            for level in ("prompt_destructive", "full", "none", "full"):
                agentcfg.register_claude(level=level, dry_run=False)
                agentcfg.register_codex(level=level, dry_run=False, use_cli=False)
                status = agentcfg.mcp_status()
                self.assertEqual(status["claude"]["permission_level"], level)
                self.assertEqual(status["codex"]["permission_level"], level)
            agentcfg.unregister_claude(dry_run=False)
            agentcfg.unregister_codex(dry_run=False)
            self.assertEqual(agentcfg.strip_claude_settings(s.settings()), agentcfg.strip_claude_settings(baseline_settings))
            self.assertEqual(s.codex_config(), baseline_codex)
            self.assertNotIn("chaotic-eink", json.loads((s.claude / ".claude.json").read_text())["mcpServers"])

    def test_foreign_edit_between_read_and_write_survives(self):
        with Scratch() as s:
            path = s.claude / "settings.json"
            injected = {"done": False}

            def foreign_writer():
                if not injected["done"]:
                    data = json.loads(path.read_text())
                    data["pixelSideKey"] = {"x": 1}
                    path.write_text(json.dumps(data, indent=2))
                    injected["done"] = True

            change = agentcfg.safe_update(path, "json", agentcfg._permission_transform("full"),
                                          agentcfg.strip_claude_settings, dry_run=False, hook_before_rename=foreign_writer)
            data = s.settings()
            self.assertEqual(data["pixelSideKey"], {"x": 1})
            self.assertIn(agentcfg.ALLOW_RULE, data["permissions"]["allow"])
            self.assertIn("redone", " ".join(change.notes))

    def test_codex_toml_foreign_tables_kept_with_cli_path(self):
        with Scratch() as s:
            fake = write_exe(s.root / "bin/codex", f"""#!/bin/sh
cat >> "$CODEX_HOME/config.toml" <<'EOT'

[mcp_servers.chaotic-eink]
command = "{agentcfg.mcp_command()}"
args = []

[mcp_servers.chaotic-eink.env]
XDG_RUNTIME_DIR = "/run/user/1000"
EOT
""")
            before = s.codex_config()
            changes = agentcfg.register_codex(level="full", dry_run=False, codex_bin=str(fake), use_cli=True)
            self.assertIn("left every foreign table dict-equal", " ".join(changes[0].notes))
            after = s.codex_config()
            self.assertEqual(agentcfg.strip_codex_config(after), agentcfg.strip_codex_config(before))
            text = (s.codex / "config.toml").read_text()
            header = text.index("[mcp_servers.chaotic-eink]")
            self.assertLess(text.index("default_tools_approval_mode", header), text.index("[mcp_servers.chaotic-eink.env]"),
                            "keys go directly under the server table, before its sub-tables")


class Hooks(unittest.TestCase):
    def test_claude_hooks_install_uninstall(self):
        with Scratch() as s:
            data = s.settings()
            data.setdefault("hooks", {}).setdefault("Stop", []).append({"hooks": [{"type": "command", "command": "other"}]})
            (s.claude / "settings.json").write_text(json.dumps(data))
            before = s.settings()
            agentcfg.hooks_install(claude=True, codex=False, use_async=True, dry_run=False)
            after = s.settings()
            pre = after["hooks"]["PreToolUse"][-1]
            self.assertEqual(pre["matcher"], "*")
            self.assertTrue(pre["hooks"][0]["async"])
            self.assertNotIn("matcher", after["hooks"]["Stop"][-1])
            self.assertNotIn("async", after["hooks"]["Stop"][-1]["hooks"][0])
            self.assertEqual(len(after["hooks"]["Stop"]), 2, "foreign Stop hook kept")
            again = agentcfg.hooks_install(claude=True, codex=False, use_async=True, dry_run=True)
            self.assertEqual(again[0].diff, "")
            self.assertTrue(agentcfg.hooks_status()["claude"]["installed"])
            agentcfg.hooks_uninstall(claude=True, codex=False, dry_run=False)
            self.assertEqual(s.settings(), before)

    def test_no_async_variant(self):
        with Scratch() as s:
            agentcfg.hooks_install(claude=True, codex=False, use_async=False, dry_run=False)
            self.assertNotIn("async", s.settings()["hooks"]["PreToolUse"][-1]["hooks"][0])

    def test_codex_hooks_need_explicit_schema_confirmation_and_report_trust(self):
        with Scratch() as s:
            with self.assertRaises(agentcfg.ConfigEditError):
                agentcfg.hooks_install(claude=False, codex=True, use_async=True, dry_run=False)
            dry = agentcfg.hooks_install(claude=False, codex=True, use_async=True, dry_run=True)
            self.assertIn("Interrupt", dry[0].diff)
            self.assertFalse((s.codex / "hooks.json").exists())
            changes = agentcfg.hooks_install(claude=False, codex=True, use_async=True, dry_run=False,
                                             confirm_codex_schema=True)
            self.assertIn("/hooks", " ".join(changes[0].notes))
            self.assertIn("untrusted", agentcfg.hooks_status()["codex"]["state"])
            self.assertIn("trusted", agentcfg.hooks_status(codex_events_seen=2)["codex"]["state"])
            agentcfg.hooks_uninstall(claude=False, codex=True, dry_run=False)
            self.assertFalse((s.codex / "hooks.json").exists(), "Chaotic created it; removed again when empty")

    def test_existing_empty_hooks_json_is_kept(self):
        with Scratch() as s:
            (s.codex / "hooks.json").write_text("{}\n")
            agentcfg.hooks_install(claude=False, codex=True, use_async=True, dry_run=False, confirm_codex_schema=True)
            agentcfg.hooks_uninstall(claude=False, codex=True, dry_run=False)
            self.assertEqual((s.codex / "hooks.json").read_text(), "{}\n")

    def test_full_round_trip_is_byte_identical(self):
        """register + hooks install (both) + hooks uninstall + unregister restores every file byte-for-byte."""
        with Scratch() as s:
            (s.claude / ".claude.json").write_text(json.dumps({"numStartups": 3, "theme": "dark"}, indent=2))
            files = (s.claude / "settings.json", s.claude / ".claude.json", s.codex / "config.toml")
            before = {p: p.read_bytes() for p in files}
            self.assertFalse((s.codex / "hooks.json").exists())
            agentcfg.register_claude(level="full", dry_run=False)
            agentcfg.register_codex(level="full", dry_run=False, use_cli=False)
            agentcfg.hooks_install(claude=True, codex=True, use_async=True, dry_run=False, confirm_codex_schema=True)
            self.assertIn("chaotic-eink", json.loads((s.claude / ".claude.json").read_text())["mcpServers"])
            agentcfg.hooks_uninstall(claude=True, codex=True, dry_run=False)
            agentcfg.unregister_claude(dry_run=False)
            agentcfg.unregister_codex(dry_run=False)
            for path in files:
                self.assertEqual(path.read_bytes(), before[path], path.name)
            self.assertFalse((s.codex / "hooks.json").exists())
            self.assertFalse(agentcfg._created_markers_path().exists())


class TomlEdit(unittest.TestCase):
    def test_set_and_remove(self):
        text = 'a = 1\n\n[x]\nk = "v"\n\n[x.sub]\nz = 2\n\n[y]\nq = 3\n'
        out = tomledit.set_keys(text, "x", {"n": 5, "k": "w"})
        parsed = tomllib.loads(out)
        self.assertEqual(parsed["x"]["n"], 5)
        self.assertEqual(parsed["x"]["k"], "w")
        self.assertEqual(parsed["x"]["sub"], {"z": 2})
        removed = tomllib.loads(tomledit.remove_table(out, "x"))
        self.assertEqual(removed, {"a": 1, "y": {"q": 3}})
        base = 'model = "x"\n\n[mcp_servers.node_repl]\ncommand = "node"\n'
        added = tomledit.set_keys(tomledit.set_keys(base, "t", {"a": 1}), "t.env", {"b": 2})
        self.assertEqual(tomledit.remove_table(added, "t"), base, "append + remove is byte-identical")
        self.assertEqual(tomllib.loads(tomledit.set_keys("", "mcp_servers.chaotic-eink", {"command": "c"})),
                         {"mcp_servers": {"chaotic-eink": {"command": "c"}}})
