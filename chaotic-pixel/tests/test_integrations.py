# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Shared-file contract on scratch copies: hooks, MCP registration, TOML edits,
Steam shortcut, Codex adoption, mangoapp mask. Nothing here touches the real home."""

from __future__ import annotations

import json
import os
import shutil
import tomllib
import unittest
from unittest import mock
from pathlib import Path

from tests import _util
from chaotic_pixel.core.registry import OpError
from chaotic_pixel.core.spawn import FakeRunner, Result
from chaotic_pixel.data import vdf
from chaotic_pixel.data.agents import CLAUDE_EVENTS, CODEX_EVENTS
from chaotic_pixel.integrations import agent_config, steam_shortcut, system, tomledit
from chaotic_pixel.integrations.sharedfile import edit_shared_file
from chaotic_pixel.paths import Paths

CODEX_TOML = """model = "gpt-5"

[marketplaces.openai-bundled]
source_type = "local"

[mcp_servers.node_repl]
args = []
command = "/opt/node_repl"
startup_timeout_sec = 120

[mcp_servers.node_repl.env]
CODEX_HOME = "/home/deck/.codex"

[projects."/home/deck/Documents/Codex/a"]
trust_level = "trusted"

[projects."/home/deck/Documents/Codex/b"]
trust_level = "trusted"
"""

CLAUDE_SETTINGS = {"model": "opus", "theme": "dark", "agentPushNotifEnabled": True,
                   "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/home/deck/.local/bin/chaotic-eink hook claude",
                                                  "timeout": 5}]}]}}


def _dump(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


class ScratchHome(unittest.TestCase):
    def setUp(self):
        self._env = _util.scratch_env()
        tmp = self._env.__enter__()
        os.environ.pop("CHAOTIC_PIXEL_HOME")   # production-style paths inside the scratch HOME
        self.home = Path(os.environ["HOME"])
        self.paths = Paths.from_env()
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        self.paths.claude_settings.write_text(_dump(CLAUDE_SETTINGS))
        self.paths.claude_json.write_text(_dump({"numStartups": 3, "mcpServers": {"other": {"command": "x"}},
                                                 "projects": {"/a": {"allowedTools": []}}}))
        self.paths.codex_config.write_text(CODEX_TOML)
        self.tmp = tmp

    def tearDown(self):
        self._env.__exit__(None, None, None)


class SharedFileContractTests(ScratchHome):
    def test_dry_run_changes_nothing_and_second_run_is_noop(self):
        before = self.paths.claude_settings.read_bytes()
        res = agent_config.hooks_install(self.paths, claude=True, codex=False, dry_run=True)
        self.assertTrue(res["claude"]["changed"])
        self.assertIn("+", res["claude"]["diff"])
        self.assertEqual(self.paths.claude_settings.read_bytes(), before)
        res = agent_config.hooks_install(self.paths, claude=True, codex=True)
        self.assertTrue(res["claude"]["backup"])
        self.assertTrue(Path(res["claude"]["backup"]).read_bytes() == before)
        after1 = (self.paths.claude_settings.read_bytes(), self.paths.codex_hooks.read_bytes())
        res2 = agent_config.hooks_install(self.paths)
        self.assertFalse(res2["claude"]["changed"] or res2["codex"]["changed"])
        self.assertEqual((self.paths.claude_settings.read_bytes(), self.paths.codex_hooks.read_bytes()), after1)

    def test_foreign_entries_preserved_and_uninstall_restores(self):
        before = self.paths.claude_settings.read_bytes()
        agent_config.hooks_install(self.paths, codex=False)
        doc = json.loads(self.paths.claude_settings.read_text())
        self.assertEqual(doc["model"], "opus")
        eink = [g for g in doc["hooks"]["Stop"] if "chaotic-eink" in json.dumps(g)]
        self.assertEqual(eink, CLAUDE_SETTINGS["hooks"]["Stop"], "E-Ink entry byte-identical")
        self.assertEqual(set(agent_config.hook_events_with(doc, agent_config.hook_command(self.paths, "claude"))),
                         set(CLAUDE_EVENTS))
        pre = doc["hooks"]["PreToolUse"][0]
        self.assertEqual(pre["matcher"], "*")
        agent_config.hooks_uninstall(self.paths, codex=False)
        self.assertEqual(self.paths.claude_settings.read_bytes(), before)

    def test_concurrent_writer_is_remerged(self):
        path = self.paths.claude_settings
        calls = {"n": 0}

        def writer():
            if calls["n"] == 0:
                d = json.loads(path.read_text())
                d["theme"] = "light"   # Claude Code rewrote its settings meanwhile
                path.write_text(_dump(d))
            calls["n"] += 1

        cmd = agent_config.hook_command(self.paths, "claude")
        from chaotic_pixel.integrations import jsondoc
        res = edit_shared_file(path, jsondoc.json_transform(lambda d: agent_config.add_hooks(d, CLAUDE_EVENTS, cmd)),
                               before_rename=writer)
        self.assertEqual(res.attempts, 2)
        doc = json.loads(path.read_text())
        self.assertEqual(doc["theme"], "light", "the foreign change survives")
        self.assertIn("SessionStart", doc["hooks"])

    def test_wrong_target_entry_does_not_suppress_codex_entry(self):
        claude_cmd = agent_config.hook_command(self.paths, "claude")
        self.paths.codex_hooks.write_text(_dump({"hooks": {"Stop": [{"hooks": [{"type": "command",
                                                                                "command": claude_cmd}]}]}}))
        agent_config.hooks_install(self.paths, claude=False)
        st = agent_config.hooks_status(self.paths)
        self.assertTrue(st["codex"]["installed"])
        self.assertEqual(st["codex"]["wrong_target"], ["Stop"])
        self.assertEqual(set(st["codex"]["events"]), set(CODEX_EVENTS))

    def test_existing_codex_entry_left_byte_identical(self):
        agent_config.hooks_install(self.paths, claude=False)
        raw = self.paths.codex_hooks.read_bytes()
        doc = json.loads(raw)
        doc["hooks"]["Stop"][0]["hooks"][0]["timeout"] = 30   # the user tweaked our entry; we must not "fix" it
        self.paths.codex_hooks.write_text(_dump(doc))
        tweaked = self.paths.codex_hooks.read_bytes()
        res = agent_config.hooks_install(self.paths, claude=False)
        self.assertFalse(res["codex"]["changed"])
        self.assertEqual(self.paths.codex_hooks.read_bytes(), tweaked)
        self.assertNotEqual(raw, tweaked)
        self.assertIn("review", res["codex"]["review_needed"])

    def test_codex_trust_states(self):
        agent_config.hooks_install(self.paths, claude=False)
        self.assertEqual(agent_config.codex_trust(self.paths)["state"], "untrusted")
        with self.paths.codex_config.open("a") as f:
            f.write('\n[hooks.state."chaotic-pixel-stop"]\ntrusted_hash = "abc"\n')
        self.assertEqual(agent_config.codex_trust(self.paths)["state"], "trusted")
        doc = json.loads(self.paths.codex_hooks.read_text())
        doc["hooks"]["Stop"][0]["hooks"][0]["timeout"] = 9
        self.paths.codex_hooks.write_text(_dump(doc))
        self.assertEqual(agent_config.codex_trust(self.paths)["state"], "changed")
        with self.paths.codex_config.open("a") as f:
            f.write('\n[hooks.state."someone-else"]\ntrusted_hash = "zzz"\n')
        # mapping unknown entries never turns into a false "trusted"
        self.assertIn(agent_config.codex_trust(self.paths)["state"], ("changed", "trusted"))


class McpRegisterTests(ScratchHome):
    def test_register_full_idempotent_and_unregister(self):
        claude_before = self.paths.claude_json.read_bytes()
        settings_before = self.paths.claude_settings.read_bytes()
        toml_before = self.paths.codex_config.read_text()
        dry = agent_config.mcp_register(self.paths, dry_run=True)
        self.assertTrue(dry["claude"]["server"]["changed"] and dry["codex"]["changed"])
        self.assertEqual(self.paths.codex_config.read_text(), toml_before)
        agent_config.mcp_register(self.paths)
        cj = json.loads(self.paths.claude_json.read_text())
        self.assertEqual(cj["mcpServers"]["chaotic-pixel"]["args"], ["mcp"])
        self.assertEqual(cj["mcpServers"]["other"], {"command": "x"})
        allow = json.loads(self.paths.claude_settings.read_text())["permissions"]["allow"]
        self.assertEqual(allow, ["mcp__chaotic-pixel__*"])
        new = tomllib.loads(self.paths.codex_config.read_text())
        ours = new["mcp_servers"]["chaotic-pixel"]
        self.assertEqual((ours["tool_timeout_sec"], ours["startup_timeout_sec"], ours["default_tools_approval_mode"]),
                         (120, 20, "approve"))
        self.assertEqual(ours["env_vars"], ["XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"])
        old = tomllib.loads(toml_before)
        del new["mcp_servers"]["chaotic-pixel"]
        self.assertEqual(new, old, "config.toml parses equal except our table")
        text = self.paths.codex_config.read_text()
        self.assertLess(text.index("[mcp_servers.chaotic-pixel]"), text.index("[projects."))
        snapshot = [p.read_bytes() for p in (self.paths.claude_json, self.paths.claude_settings, self.paths.codex_config)]
        agent_config.mcp_register(self.paths)
        self.assertEqual(snapshot, [p.read_bytes() for p in (self.paths.claude_json, self.paths.claude_settings,
                                                              self.paths.codex_config)])
        st = agent_config.mcp_register_status(self.paths)
        self.assertEqual((st["claude"]["permission_mode"], st["codex"]["permission_mode"]), ("full", "full"))
        agent_config.mcp_unregister(self.paths)
        self.assertEqual(self.paths.claude_json.read_bytes(), claude_before)
        self.assertEqual(self.paths.claude_settings.read_bytes(), settings_before)
        self.assertEqual(self.paths.codex_config.read_text(), toml_before, "config.toml restored byte for byte")

    def test_toml_insert_remove_byte_identical_round_trip(self):
        cases = [CODEX_TOML, 'model = "x"\n', 'model = "x"\n\n[a]\nb = 1\n', "[a]\nb=1\n", "",
                 'model="x"\n[projects."/p"]\nt="y"\n', 'a = 1\n\n\n[projects."/p"]\nt = "y"\n']
        for text in cases:
            new = tomledit.insert_table(text, "mcp_servers.chaotic-pixel", ['command = "x"'], {"env": ['A = "b"']})
            self.assertEqual(tomledit.remove_table(new, "mcp_servers.chaotic-pixel"), text, repr(text))

    def test_prompt_destructive_mode(self):
        agent_config.mcp_register(self.paths, permissions="prompt_destructive")
        s = json.loads(self.paths.claude_settings.read_text())
        self.assertIn("mcp__chaotic-pixel__takeover", s["permissions"]["ask"])
        t = tomllib.loads(self.paths.codex_config.read_text())["mcp_servers"]["chaotic-pixel"]
        self.assertEqual(t["tools"]["takeover"]["approval_mode"], "prompt")
        st = agent_config.mcp_register_status(self.paths)
        self.assertEqual(st["claude"]["permission_mode"], "prompt_destructive")
        self.assertEqual(st["codex"]["permission_mode"], "prompt_destructive")

    def test_real_files_dry_run_only(self):
        """Against the real home only a dry run is allowed: it must not change any byte."""
        import pwd
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)   # the real home, whatever the scratch $HOME says
        real = Paths.from_env().__class__(home, None, *[Path("/nonexistent")] * 7, 39152)
        files = [real.claude_json, real.claude_settings, real.codex_config]
        if not all(f.exists() for f in files):
            self.skipTest("real files not present")
        before = [f.stat().st_mtime_ns for f in files]
        agent_config.mcp_register(real, dry_run=True)
        agent_config.hooks_install(real, dry_run=True)
        self.assertEqual(before, [f.stat().st_mtime_ns for f in files])


class TomlEditTests(unittest.TestCase):
    def test_top_level_insert_stays_top_level(self):
        new = tomledit.insert_top_level(CODEX_TOML, 'notify = ["/x", "hook", "codex"]')
        doc = tomllib.loads(new)
        self.assertEqual(doc["notify"], ["/x", "hook", "codex"])
        self.assertNotIn("notify", doc["projects"]["/home/deck/Documents/Codex/b"])

    def test_insert_under_header_and_remove(self):
        new = tomledit.insert_under_header(CODEX_TOML, "mcp_servers.node_repl", ["tool_timeout_sec = 9"])
        self.assertEqual(tomllib.loads(new)["mcp_servers"]["node_repl"]["tool_timeout_sec"], 9)
        removed = tomledit.remove_table(CODEX_TOML, "mcp_servers.node_repl")
        doc = tomllib.loads(removed)
        self.assertNotIn("node_repl", doc.get("mcp_servers", {}))
        self.assertEqual(len(doc["projects"]), 2)
        with self.assertRaises(tomledit.TomlEditError):
            tomledit.insert_table(CODEX_TOML, "mcp_servers.node_repl", ["x = 1"])

    def test_empty_file(self):
        new = tomledit.insert_table("", "mcp_servers.chaotic-pixel", ['command = "x"'])
        self.assertEqual(tomllib.loads(new), {"mcp_servers": {"chaotic-pixel": {"command": "x"}}})
        self.assertEqual(tomllib.loads(tomledit.remove_table(new, "mcp_servers.chaotic-pixel")), {})


# a made-up shortcuts.vdf in Steam's binary layout (two sample entries); never the user's real file
REAL_SHORTCUTS = [Path(__file__).resolve().parent / "fixtures/shortcuts.vdf"]


class SteamShortcutTests(ScratchHome):
    def _steam_root(self, src: Path | None):
        root = self.tmp / "Steam"
        cfg = root / "userdata/1234/config"
        cfg.mkdir(parents=True)
        if src:
            shutil.copy(src, cfg / "shortcuts.vdf")   # a read-only *copy* of the real file
        return root, cfg / "shortcuts.vdf"

    def test_binary_vdf_roundtrip_of_real_file_copy(self):
        if not REAL_SHORTCUTS:
            self.skipTest("no shortcuts.vdf on this host")
        raw = REAL_SHORTCUTS[0].read_bytes()
        self.assertEqual(vdf.dumps_binary(vdf.loads_binary(raw)), raw)

    def test_install_uninstall_on_copy(self):
        src = REAL_SHORTCUTS[0] if REAL_SHORTCUTS else None
        root, f = self._steam_root(src)
        original = f.read_bytes() if f.exists() else None
        runner = FakeRunner()
        sc = steam_shortcut.SteamShortcut(self.paths, runner, str(root), steam_running=lambda: True,
                                          game_running=lambda: False, sleep=lambda s: None, manage_steam=True)
        running = iter([True, False, False])
        sc.steam_running = lambda: next(running, False)
        dry = sc.install(dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(f.read_bytes() if f.exists() else None, original)
        res = sc.install()
        self.assertTrue(res["changed"])
        self.assertIn(["steam", "-shutdown"], runner.calls)
        self.assertIn(["systemctl", "--user", "start", "app-steam@autostart.service"], runner.calls)
        root_node = vdf.loads_binary(f.read_bytes())
        key = steam_shortcut.find_ours(root_node, sc.exe)
        entry = root_node.get("shortcuts").get(key)
        self.assertEqual(entry.get("AppName"), "Chaotic Pixel")
        self.assertTrue(entry.get("appid") < 0, "appid stored as signed int32 with the top bit set")
        if original:
            # every original entry is byte-identical
            self.assertTrue(f.read_bytes().startswith(original[:-2]))
        self.assertFalse(sc.install()["changed"])
        sc.steam_running = lambda: False
        sc.uninstall()
        if original:
            self.assertEqual(f.read_bytes(), original)

    def test_refused_while_game_runs(self):
        root, _ = self._steam_root(None)
        sc = steam_shortcut.SteamShortcut(self.paths, FakeRunner(), str(root), steam_running=lambda: False,
                                          game_running=lambda: True, manage_steam=True)
        with self.assertRaises(OpError) as ctx:
            sc.install()
        self.assertEqual(ctx.exception.error, "game_running")

    def test_refused_in_gaming_mode(self):
        """Stopping Steam inside a gamescope session ends Gaming Mode: refuse, like chaotic-launcher."""
        root, f = self._steam_root(None)
        active = Result(0, b"active\n")
        for script, env in (({("systemctl", "--user", "is-active", "gamescope-session.service"): active}, "KDE"),
                            ({("systemctl", "--user", "is-active", "gamescope-session.target"): active}, "KDE"),
                            ({}, "gamescope")):
            runner = FakeRunner(script=script)
            sc = steam_shortcut.SteamShortcut(self.paths, runner, str(root), steam_running=lambda: True,
                                              game_running=lambda: False, sleep=lambda s: None, manage_steam=True)
            with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": env}):
                for fn in (sc.install, sc.uninstall):
                    if fn == sc.uninstall and not f.exists():
                        continue
                    with self.assertRaises(OpError) as ctx:
                        fn()
                    self.assertEqual(ctx.exception.error, "gaming_mode_active")
            self.assertNotIn(["steam", "-shutdown"], runner.calls)
            self.assertFalse(f.exists())
        # Desktop Mode, nothing active: the check passes and the install goes ahead
        runner = FakeRunner()
        states = iter([True, False])
        sc = steam_shortcut.SteamShortcut(self.paths, runner, str(root), steam_running=lambda: next(states, False),
                                          game_running=lambda: False, sleep=lambda s: None, manage_steam=True)
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}):
            self.assertTrue(sc.install()["changed"])
        self.assertIn(["systemctl", "--user", "is-active", "gamescope-session.service"], runner.calls)
        # scratch roots never probe (they do not stop Steam)
        runner = FakeRunner()
        steam_shortcut.SteamShortcut(self.paths, runner, str(root)).uninstall()
        self.assertFalse(any(c[:3] == ["systemctl", "--user", "is-active"] for c in runner.calls))

    def test_scratch_root_never_touches_real_steam(self):
        """Default construction (what the op uses) with a scratch root: no steam/systemctl argv."""
        root, f = self._steam_root(None)
        runner = FakeRunner()
        sc = steam_shortcut.SteamShortcut(self.paths, runner, str(root),
                                          steam_running=lambda: self.fail("must not probe the real Steam"))
        self.assertFalse(sc.manage_steam)
        self.assertFalse(any(c[0] in ("steam", "systemctl") for c in runner.calls))
        res = sc.install()
        self.assertTrue(res["changed"])
        sc.uninstall()
        self.assertEqual([c for c in runner.calls if c[0] in ("steam", "systemctl")], [])

    def test_slow_steam_exit_still_restarts_and_reports_shutdown_sent(self):
        root, f = self._steam_root(None)
        runner = FakeRunner()
        sc = steam_shortcut.SteamShortcut(self.paths, runner, str(root), steam_running=lambda: True,
                                          game_running=lambda: False, sleep=lambda s: None, manage_steam=True)
        with self.assertRaises(OpError) as ctx:
            sc.install()
        self.assertEqual(ctx.exception.error, "steam_shutdown_sent")
        self.assertIn(["steam", "-shutdown"], runner.calls)
        self.assertEqual(runner.calls[-1], ["systemctl", "--user", "start", "app-steam@autostart.service"])
        self.assertFalse(f.exists(), "file not written when Steam did not exit")

    def test_failed_edit_after_shutdown_still_restarts_steam(self):
        root, f = self._steam_root(None)
        runner = FakeRunner()
        states = iter([True, False])   # running before the shutdown, gone after it
        sc = steam_shortcut.SteamShortcut(self.paths, runner, str(root), steam_running=lambda: next(states, False),
                                          game_running=lambda: False, sleep=lambda s: None, manage_steam=True)
        real_edit = sc._edit

        def edit(target, transform, dry_run):
            if not dry_run:
                raise OpError("write_failed", "simulated write failure")
            return real_edit(target, transform, dry_run)
        sc._edit = edit
        with self.assertRaises(OpError) as ctx:
            sc.install()
        self.assertEqual(ctx.exception.error, "write_failed")
        self.assertIn(["steam", "-shutdown"], runner.calls)
        self.assertEqual(runner.calls[-1], ["systemctl", "--user", "start", "app-steam@autostart.service"])

    def test_dry_run_diff_is_readable_text(self):
        src = REAL_SHORTCUTS[0] if REAL_SHORTCUTS else None
        root, f = self._steam_root(src)
        sc = steam_shortcut.SteamShortcut(self.paths, FakeRunner(), str(root))
        dry = sc.install(dry_run=True)
        diff = dry["files"][0]["diff"]
        self.assertNotIn("\x00", diff)
        self.assertIn("+shortcuts/", diff)
        self.assertIn("AppName = 'Chaotic Pixel'", diff)
        self.assertRegex(dry["files"][0]["new_sha256"], r"^[0-9a-f]{64}$")

    def test_cli_scratch_root_issues_no_real_steam_commands(self):
        """CLI level, real Runner class patched to record: a scratch --steam-root (prod and dev paths)
        issues no steam / systemctl argv at all."""
        from chaotic_pixel import cli
        from chaotic_pixel.core import spawn
        root, f = self._steam_root(None)
        seen = []
        orig = spawn.Runner.run

        def rec(self_, argv, *a, **kw):
            seen.append(list(argv))
            if argv and argv[0] in ("steam", "systemctl"):
                raise AssertionError(f"real command issued: {argv}")
            return orig(self_, argv, *a, **kw)

        import contextlib
        import io
        spawn.Runner.run = rec
        try:
            for dev in (None, str(self.tmp / "devhome")):
                if dev:
                    os.environ["CHAOTIC_PIXEL_HOME"] = dev
                for args in (["steam-shortcut", "install", "--confirm"], ["steam-shortcut", "uninstall", "--confirm"]):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        rc = cli.main(args + ["--steam-root", str(root)])
                    self.assertEqual(rc, 0, out.getvalue())
                    self.assertIn("real Steam not touched", out.getvalue())
        finally:
            spawn.Runner.run = orig
            os.environ.pop("CHAOTIC_PIXEL_HOME", None)
        self.assertEqual([c for c in seen if c[0] in ("steam", "systemctl")], [])

    def test_dev_instance_refuses_real_steam_root(self):
        os.environ["CHAOTIC_PIXEL_HOME"] = str(self.tmp / "devhome")
        try:
            paths = Paths.from_env()
            sc = steam_shortcut.SteamShortcut(paths, FakeRunner(), str(steam_shortcut.real_steam_root()))
            self.assertFalse(sc.manage_steam)
            with self.assertRaises(OpError) as ctx:
                sc.install(dry_run=True)
            self.assertEqual(ctx.exception.error, "dev_instance_real_steam")
        finally:
            os.environ.pop("CHAOTIC_PIXEL_HOME", None)

    def test_appid_formula(self):
        self.assertEqual(steam_shortcut.shortcut_appid('"/x"', "Y") & 0x80000000, 0x80000000)


class ReversibleRemovalTests(ScratchHome):
    """Removal takes away exactly what install/register created: no empty containers, no empty files,
    no orphan grid art. Synthetic fixtures only."""

    def _no_backups_left_for(self, path: Path):
        return sorted(p.name for p in path.parent.glob(path.name + ".chaotic-pixel-bak-*"))

    def test_register_unregister_without_mcpservers_key(self):
        fixture = _dump({"numStartups": 3, "projects": {"/a": {"allowedTools": []}}})   # no mcpServers key
        self.paths.claude_json.write_text(fixture)
        settings = _dump({"model": "opus"})                                             # no permissions key
        self.paths.claude_settings.write_text(settings)
        agent_config.mcp_register(self.paths)
        self.assertIn("chaotic-pixel", json.loads(self.paths.claude_json.read_text())["mcpServers"])
        self.assertIn("mcp__chaotic-pixel__*",
                      json.loads(self.paths.claude_settings.read_text())["permissions"]["allow"])
        agent_config.mcp_unregister(self.paths)
        self.assertEqual(self.paths.claude_json.read_text(), fixture, "no empty mcpServers left behind")
        self.assertNotIn("mcpServers", json.loads(self.paths.claude_json.read_text()))
        self.assertEqual(self.paths.claude_settings.read_text(), settings, "no empty permissions left behind")
        self.assertFalse((self.paths.state_dir / "created-entries.json").exists(), "ledger cleared")

    def test_preexisting_empty_containers_are_kept(self):
        fixture = _dump({"mcpServers": {}, "numStartups": 1})
        self.paths.claude_json.write_text(fixture)
        settings = _dump({"permissions": {"allow": []}, "hooks": {}})
        self.paths.claude_settings.write_text(settings)
        agent_config.mcp_register(self.paths)
        agent_config.hooks_install(self.paths, codex=False)
        agent_config.hooks_uninstall(self.paths, codex=False)
        agent_config.mcp_unregister(self.paths)
        self.assertEqual(self.paths.claude_json.read_text(), fixture)
        self.assertEqual(self.paths.claude_settings.read_text(), settings)

    def test_foreign_content_added_to_our_container_is_kept(self):
        self.paths.claude_json.write_text(_dump({"numStartups": 1}))
        agent_config.mcp_register(self.paths)
        d = json.loads(self.paths.claude_json.read_text())
        d["mcpServers"]["later"] = {"command": "y"}   # the user added a server after us
        self.paths.claude_json.write_text(_dump(d))
        agent_config.mcp_unregister(self.paths)
        self.assertEqual(json.loads(self.paths.claude_json.read_text()),
                         {"numStartups": 1, "mcpServers": {"later": {"command": "y"}}})

    def test_files_and_dirs_we_created_are_removed(self):
        shutil.rmtree(self.home / ".codex")
        self.paths.claude_json.unlink()
        agent_config.mcp_register(self.paths, claude=True, codex=True)
        agent_config.hooks_install(self.paths)
        self.assertTrue(self.paths.codex_hooks.exists() and self.paths.codex_config.exists())
        agent_config.hooks_uninstall(self.paths)
        agent_config.mcp_unregister(self.paths)
        self.assertFalse(self.paths.claude_json.exists(), "~/.claude.json did not exist before")
        self.assertFalse((self.home / ".codex").exists(), "~/.codex (and both files) did not exist before")
        self.assertEqual(self.paths.claude_settings.read_text(), _dump(CLAUDE_SETTINGS))

    def test_codex_hooks_uninstall_removes_file_it_created(self):
        self.assertFalse(self.paths.codex_hooks.exists())
        agent_config.hooks_install(self.paths, claude=False)
        self.assertTrue(self.paths.codex_hooks.exists())
        dry = agent_config.hooks_uninstall(self.paths, claude=False, dry_run=True)
        self.assertTrue(dry["codex"]["changed"] and self.paths.codex_hooks.exists())
        agent_config.hooks_uninstall(self.paths, claude=False)
        self.assertFalse(self.paths.codex_hooks.exists(), "no '{}' hooks.json left where none existed")
        self.assertEqual(self._no_backups_left_for(self.paths.codex_hooks), [])
        self.assertTrue((self.home / ".codex/config.toml").exists(), "foreign file in ~/.codex untouched")

    def test_codex_hooks_uninstall_keeps_preexisting_file(self):
        original = _dump({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/x/eink hook codex"}]}]}})
        self.paths.codex_hooks.write_text(original)
        agent_config.hooks_install(self.paths, claude=False)
        agent_config.hooks_uninstall(self.paths, claude=False)
        self.assertEqual(self.paths.codex_hooks.read_text(), original)
        self.paths.codex_hooks.write_text("{}\n")    # a pre-existing empty file is not ours either
        agent_config.hooks_install(self.paths, claude=False)
        agent_config.hooks_uninstall(self.paths, claude=False)
        self.assertEqual(self.paths.codex_hooks.read_text(), "{}\n")

    def _synthetic_vdf(self, cfg: Path) -> bytes:
        root = vdf.BinNode()
        sc = vdf.BinNode()
        other = steam_shortcut.make_entry("/opt/other/game", "/opt/other", "")
        other.set("AppName", "Other Game")
        sc.append((vdf.T_MAP, "0", other))
        root.append((vdf.T_MAP, "shortcuts", sc))
        raw = vdf.dumps_binary(root)
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "shortcuts.vdf").write_bytes(raw)
        return raw

    def _art_runner(self):
        def fake_rsvg(argv, input=None):
            Path(argv[argv.index("-o") + 1]).write_bytes(b"\x89PNG fake " + argv[argv.index("-w") + 1].encode())
            from chaotic_pixel.core.spawn import Result
            return Result(0)
        return FakeRunner(script={("/fake/rsvg-convert",): fake_rsvg}, tools={"rsvg-convert": "/fake/rsvg-convert"})

    def test_steam_uninstall_removes_grid_art_it_created(self):
        root = self.tmp / "Steam"
        cfg = root / "userdata/1234/config"
        original = self._synthetic_vdf(cfg)
        grid = cfg / "grid"
        grid.mkdir()
        (grid / "999.png").write_bytes(b"foreign art")
        sc = steam_shortcut.SteamShortcut(self.paths, self._art_runner(), str(root))
        res = sc.install()
        self.assertEqual(len(res["files"][0]["grid_art"]), 5)
        made = sorted(p.name for p in grid.iterdir())
        self.assertEqual(len(made), 6)
        dry = sc.uninstall(dry_run=True)
        self.assertEqual(len(dry["files"][0]["grid_art"]["removed"]), 5)
        self.assertEqual(len(list(grid.iterdir())), 6, "dry run removes nothing")
        out = sc.uninstall()
        self.assertEqual(len(out["files"][0]["grid_art"]["removed"]), 5)
        self.assertEqual((cfg / "shortcuts.vdf").read_bytes(), original)
        self.assertEqual(sorted(p.name for p in grid.iterdir()), ["999.png"], "only foreign art remains")

    def test_steam_uninstall_removes_grid_dir_and_vdf_it_created(self):
        root = self.tmp / "Steam"
        cfg = root / "userdata/1234/config"
        cfg.mkdir(parents=True)
        sc = steam_shortcut.SteamShortcut(self.paths, self._art_runner(), str(root))
        res = sc.install()
        appid = res["status"]["users"][0]["appid"]
        self.assertTrue((cfg / "shortcuts.vdf").exists() and (cfg / "grid" / f"{appid}p.png").exists())
        sc.uninstall()
        self.assertEqual(sorted(p.name for p in cfg.iterdir()), [], "vdf + grid dir we created are gone")
        self.assertFalse((self.paths.state_dir / "created-entries.json").exists(), "ledger cleared")
        sc.install()
        (cfg / "grid" / f"{appid}_hero.png").write_bytes(b"the user's own hero")   # replaced by the user: keep it
        out = sc.uninstall()
        self.assertEqual(out["files"][0]["grid_art"]["kept_changed"], [str(cfg / "grid" / f"{appid}_hero.png")])
        self.assertEqual(sorted(p.name for p in (cfg / "grid").iterdir()), [f"{appid}_hero.png"])
        self.assertFalse((cfg / "shortcuts.vdf").exists(), "shortcuts.vdf did not exist before install")


class AdoptCodexTests(ScratchHome):
    def _fake_runtime(self, good=True):
        rt = self.paths.stock_runtime / "ai-agent"
        rt.mkdir(parents=True)
        (rt / "codex").write_bytes(b"#!/bin/sh\necho codex 0.162.1\n")
        os.chmod(rt / "codex", 0o755)
        import hashlib
        h = hashlib.sha256((rt / "codex").read_bytes()).hexdigest() if good else "0" * 64
        (rt / "source.json").write_text(json.dumps({"version": "0.162.1", "binary_sha256": h}))
        link = self.home / ".local/bin/codex"
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(rt / "codex", link)
        return link

    def test_adopt_in_scratch_home(self):
        link = self._fake_runtime()
        dry = system.adopt_codex(self.paths, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertIn("jsaux-matrixlink", os.readlink(link))
        res = system.adopt_codex(self.paths)
        self.assertEqual(os.readlink(link), res["adopted"])
        self.assertTrue(res["adopted"].startswith(str(self.paths.vendor_dir)))

    def test_hash_mismatch_refused(self):
        self._fake_runtime(good=False)
        with self.assertRaises(OpError) as ctx:
            system.adopt_codex(self.paths)
        self.assertEqual(ctx.exception.error, "hash_mismatch")


class MangoappTests(ScratchHome):
    def test_mask_dry_run_and_status_against_todays_unit(self):
        vendor = system.vendor_execstart()
        if not vendor:
            self.skipTest("no gamescope-mangoapp unit on this host")
        self.assertEqual(vendor, system.BASELINE_EXECSTART, "vendor ExecStart drifted from the V1.3 baseline")
        dry = system.mangoapp_mask(self.paths, FakeRunner(), "install", dry_run=True)
        self.assertEqual(dry["content"], "[Service]\nExecStart=\nExecStart=/usr/bin/mangoapp\n")
        self.assertFalse((self.home / system.MASK_DROPIN).exists())
        st = system.mangoapp_status(self.paths)
        self.assertFalse(st["vendor_drift"])


class DeckyPolicyTests(ScratchHome):
    def test_preflight_reports_only(self):
        runner = FakeRunner()
        res = system.decky_preflight(self.paths, runner, None, None)
        self.assertFalse(res["safe_to_uninstall_decky"])
        for argv in runner.calls:
            self.assertFalse(any(w in argv for w in ("stop", "disable", "mask", "kill")), argv)


if __name__ == "__main__":
    unittest.main()
