# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Registry, schema, CLI/MCP coverage and source-tree rules."""

from __future__ import annotations

import ast
import json
import re
import unittest

from tests import _util
from chaotic_pixel.cli import build_parser, normalize_argv
from chaotic_pixel.core.registry import CLI_ALIASES, TRANSPORT_COMMANDS, OpError
from chaotic_pixel.core.schema import SchemaError, validate
from chaotic_pixel.mcp.server import tool_list
from chaotic_pixel.ops import load_all

REG = load_all()
PKG = _util.SRC / "chaotic_pixel"


class SchemaTests(unittest.TestCase):
    def test_validate(self):
        s = {"type": "object", "properties": {"a": {"type": "integer", "minimum": 1, "default": 5},
                                              "b": {"type": "string", "enum": ["x", "y"]}},
             "required": ["b"], "additionalProperties": False}
        self.assertEqual(validate(s, {"b": "x"}), {"b": "x", "a": 5})
        for bad in ({}, {"b": "z"}, {"b": "x", "a": 0}, {"b": "x", "c": 1}, {"b": "x", "a": True}):
            with self.assertRaises(SchemaError):
                validate(s, bad)
        self.assertEqual(validate({"type": "integer"}, 3.0), 3)


class RegistryTests(unittest.TestCase):
    def test_every_op_is_described(self):
        self.assertGreater(len(REG.ops), 80)
        for op in REG:
            self.assertTrue(op.description and len(op.description) > 15, op.name)
            self.assertEqual(op.params.get("type"), "object", op.name)
            self.assertIs(op.params.get("additionalProperties"), False, op.name)
            for name, sch in op.params.get("properties", {}).items():
                self.assertIn("type", sch, f"{op.name}.{name}")
            if op.guarded:
                self.assertIn("confirm", op.params["properties"], op.name)
            self.assertLess(len(json.dumps(op.params)), 8192, f"{op.name} schema over 8 KB (Codex limit)")

    def test_guarded_requires_confirm(self):
        with self.assertRaises(OpError) as ctx:
            REG.call(None, "takeover", {})
        self.assertEqual(ctx.exception.error, "confirm_required")
        with self.assertRaises(OpError) as ctx:
            REG.call(None, "set_brightness", {"percent": 101})
        self.assertEqual(ctx.exception.error, "invalid_params")

    def test_m1_scope_later_ops_not_registered(self):
        for later in ("raw_command", "play_builtin_animation", "rotation_set", "layout_set", "chord_set",
                      "test_pattern"):
            self.assertNotIn(later, REG)

    def test_shared_file_ops_are_local_with_dry_run(self):
        for name in ("mcp_register", "mcp_unregister", "hooks_install", "hooks_uninstall", "steam_shortcut_install",
                     "steam_shortcut_uninstall", "adopt_codex", "mangoapp_mask"):
            op = REG.get(name)
            self.assertTrue(op.local, name)
            self.assertIn("dry_run", op.params["properties"], name)


class CliCoverageTests(unittest.TestCase):
    """7.1 test 1: every CLI subcommand except the transports is an op or an alias of one."""

    def test_cli_tree_matches_registry(self):
        ap = build_parser(REG)
        sub = next(a for a in ap._actions if a.__class__.__name__ == "_SubParsersAction")
        names = set(sub.choices)
        self.assertEqual(names - set(TRANSPORT_COMMANDS), set(REG.ops))
        for words, (opname, _fixed) in CLI_ALIASES.items():
            self.assertIn(opname, REG, words)

    def test_aliases_and_dashes(self):
        self.assertEqual(normalize_argv(["adopt-codex", "--dry-run"])[0], ["adopt_codex", "--dry-run"])
        self.assertEqual(normalize_argv(["hooks", "install", "--claude"])[0], ["hooks_install", "--claude"])
        argv, fixed = normalize_argv(["mangoapp-mask", "status"])
        self.assertEqual((argv, fixed), (["mangoapp_mask"], {"action": "status"}))
        self.assertEqual(normalize_argv(["register", "--dry-run"])[0][0], "mcp_register")

    def test_single_client_flag_means_only_that_client(self):
        from chaotic_pixel.cli import collect_params
        argv = ["hooks_install", "--claude", "--dry-run"]
        ns = build_parser(REG).parse_args(argv)
        p = collect_params(REG.get("hooks_install"), ns, {}, argv)
        self.assertEqual((p.get("claude"), p.get("codex"), p.get("dry_run")), (True, False, True))


class McpListTests(unittest.TestCase):
    """7.1 test 4 (static half): tools/list equals the registry with annotations."""

    def test_tool_list(self):
        tools = tool_list(REG)
        self.assertEqual({t["name"] for t in tools}, set(REG.ops))
        for t in tools:
            ann = t["annotations"]
            for k in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIn(k, ann)
        destructive = {t["name"] for t in tools if t["annotations"]["destructiveHint"]}
        for name in ("takeover", "handback", "steam_shortcut_install", "mcp_unregister", "asset_delete", "service",
                     "app_uninstall", "app_rollback", "hooks_uninstall", "codex_logout", "adopt_codex", "agent_clear",
                     "config_import", "mangoapp_mask"):
            self.assertIn(name, destructive)


def _py_files():
    return sorted(p for p in PKG.rglob("*.py") if "__pycache__" not in p.parts)


class SourceTreeTests(unittest.TestCase):
    def test_subprocess_only_in_allowed_modules(self):
        allowed = {"core/spawn.py", "core/power.py"}
        offenders = []
        for f in _py_files():
            rel = str(f.relative_to(PKG))
            tree = ast.parse(f.read_text())
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                if "subprocess" in names and rel not in allowed:
                    offenders.append(rel)
        self.assertEqual(offenders, [])

    def test_never_reads_consuming_fps_sources(self):
        pat = re.compile(r"stats\.pipe|startup\.socket|msgrcv|msgget")
        hits = [str(f) for f in _py_files() if pat.search(f.read_text().replace("Never opened: the mangoapp SysV "
                                                                                "queue and the gamescope-stats FIFOs.", ""))]
        self.assertEqual(hits, [])

    def test_never_writes_codex_hook_trust(self):
        forbidden = ("--dangerously-bypass-hook-trust",)
        for f in _py_files():
            text = f.read_text()
            for s in forbidden:
                self.assertFalse(s in text, str(f))
            if "trusted_hash" in text:   # only the read-only status parser may mention it
                self.assertEqual(f.name, "agent_config.py", f)
                self.assertNotIn("trusted_hash\"] =", text)
                self.assertNotIn("trusted_hash =", text)

    def test_never_stops_or_removes_decky(self):
        pat = re.compile(r"(stop|disable|mask|kill)[\"', ]+plugin_loader|rm[\"', -]+.*homebrew")
        for f in _py_files():
            self.assertIsNone(pat.search(f.read_text()), f)
        for sh in (_util.ROOT / "install").rglob("*.sh"):
            self.assertIsNone(pat.search(sh.read_text()), sh)

    def test_factory_test_command_never_built(self):
        for f in _py_files():
            if f.name in ("dy_frame.py", "virtual_panel.py"):
                continue
            self.assertFalse("0xF0" in f.read_text(), str(f))

    def test_probe_imports_match_startup(self):
        probe = re.search(r"PROBE='import ([^;]+);", (_util.ROOT / "install/templates/chaotic-pixel.sh").read_text())
        mods = set(probe.group(1).split(","))
        self.assertEqual(mods, {"sys", "termios", "json", "ssl", "zoneinfo", "ctypes", "http.server", "tomllib"})


class TempHygieneTests(unittest.TestCase):
    """/tmp is RAM; every test temp lives under one per-run dir removed at exit."""

    def test_run_tmp_root_is_active(self):
        import os
        import tests
        root = tests._RUN_TMP
        self.assertEqual(os.environ.get("TMPDIR"), root)           # subprocesses inherit it
        d = _util.mkdtemp(self)
        self.assertEqual(str(d.parent), root)
        self.assertTrue(d.is_dir())

    def test_no_bare_mkdtemp_in_tests(self):
        """Temp dirs must come from _util.mkdtemp (cleaned per test) or a context manager."""
        for f in sorted((_util.ROOT / "tests").glob("test_*.py")):
            self.assertIsNone(re.search(r"\btempfile\.mkdtemp\(", f.read_text()), f.name)


if __name__ == "__main__":
    unittest.main()
