# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Theme: the shared setting file, 'system' detection, Gaming Mode, palettes and their contrast."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from chaotic_installer import plan, theme, ui

REPO = Path(__file__).resolve().parents[2]
DESKTOP = {"XDG_CURRENT_DESKTOP": "KDE"}


def fake_run(stdout="", code=0, error=None):
    def run(argv, **_kw):
        if error:
            raise error
        return SimpleNamespace(returncode=code, stdout=stdout)
    return run


class Setting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ci-theme-")
        self.path = Path(self.tmp.name) / "chaotic" / "theme.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_is_dark_without_a_file(self):
        self.assertEqual(theme.read_setting(self.path), "dark")
        self.assertEqual(theme.DEFAULT, "dark")

    def test_invalid_contents_fall_back_to_dark(self):
        self.path.parent.mkdir(parents=True)
        for text in ("not json", "[1, 2]", '{"theme": "purple"}', '{"theme": 1}', "{}", ""):
            self.path.write_text(text)
            self.assertEqual(theme.read_setting(self.path), "dark", text)

    def test_read_is_capped_non_blocking_and_link_free(self):
        import time
        self.path.parent.mkdir(parents=True)
        os.mkfifo(self.path)
        started = time.monotonic()
        self.assertEqual(theme.read_setting(self.path), "dark", "a FIFO never blocks the installer")
        self.assertLess(time.monotonic() - started, 1)
        self.path.unlink()
        real = self.path.parent / "real.json"
        real.write_text('{"theme": "light"}')
        self.path.symlink_to(real)
        self.assertEqual(theme.read_setting(self.path), "dark", "a symlink is not followed")
        self.path.unlink()
        self.path.write_text('{"theme": "light", "pad": "' + "x" * 5000 + '"}')
        self.assertEqual(theme.read_setting(self.path), "dark", "oversized")
        self.path.write_text('{"theme": "light"}')
        self.assertEqual(theme.read_setting(self.path), "light")

    def test_write_then_read_keeps_other_keys(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"other": 5}')
        for value in ("light", "system", "dark"):
            theme.write_setting(value, self.path)
            self.assertEqual(theme.read_setting(self.path), value)
        self.assertEqual(json.loads(self.path.read_text()), {"other": 5, "theme": "dark"})
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["theme.json"], "no temp files left")

    def test_written_file_is_a_normal_config_file(self):
        """mkstemp makes 0600: the shared file gets the usual umask mode so other windows can read it."""
        old = os.umask(0o022)
        try:
            theme.write_setting("light", self.path)
        finally:
            os.umask(old)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)

    def test_failed_write_leaves_no_temp_file(self):
        self.path.parent.mkdir(parents=True)
        real = json.dump

        def broken(*_a, **_k):
            raise OSError("disk full")
        json.dump = broken
        try:
            with self.assertRaises(OSError):
                theme.write_setting("light", self.path)
        finally:
            json.dump = real
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_write_refuses_unknown_values(self):
        with self.assertRaises(ValueError):
            theme.write_setting("blue", self.path)
        self.assertFalse(self.path.exists())

    def test_config_path_follows_xdg(self):
        self.assertEqual(theme.config_path({"XDG_CONFIG_HOME": "/x"}), Path("/x/chaotic/theme.json"))
        self.assertEqual(theme.config_path({"HOME": "/h"}), Path("/h/.config/chaotic/theme.json"))

    def test_command_line_used_by_setup(self):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env.update(XDG_CONFIG_HOME=self.tmp.name, PYTHONPATH=str(REPO / "installer"))
        cmd = ["/usr/bin/python3", "-B", "-S", "-P", "-m", "chaotic_installer.theme"]
        r = subprocess.run(cmd + ["set", "light"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(self.path.read_text()), {"theme": "light"})
        r = subprocess.run(cmd + ["get"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "light")
        r = subprocess.run(cmd + ["set", "neon"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(self.path.read_text()), {"theme": "light"}, "a bad value changes nothing")


class Resolve(unittest.TestCase):
    def test_explicit_choices(self):
        self.assertEqual(theme.resolve("dark", DESKTOP), "dark")
        self.assertEqual(theme.resolve("light", DESKTOP), "light")
        self.assertEqual(theme.resolve("bogus", DESKTOP), "dark")
        self.assertEqual(theme.resolve(None, DESKTOP), "dark")

    def test_gaming_mode_is_always_dark(self):
        for env in ({"XDG_CURRENT_DESKTOP": "gamescope"}, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}):
            self.assertEqual(theme.resolve("light", env), "dark")
            self.assertEqual(theme.resolve("system", env, fake_run("(<uint32 2>,)")), "dark")

    def test_system_reads_the_portal(self):
        self.assertEqual(theme.resolve("system", DESKTOP, fake_run("(<uint32 1>,)\n")), "dark")
        self.assertEqual(theme.resolve("system", DESKTOP, fake_run("(<uint32 2>,)\n")), "light")
        self.assertEqual(theme.resolve("system", DESKTOP, fake_run("(<<uint32 2>>,)\n")), "light")

    def test_system_falls_back_to_kdeglobals_then_dark(self):
        with tempfile.TemporaryDirectory(prefix="ci-kde-") as d:
            env = dict(DESKTOP, XDG_CONFIG_HOME=d)
            no_portal = fake_run(code=1)
            self.assertEqual(theme.resolve("system", env, no_portal), "dark", "nothing known: dark")
            kde = Path(d) / "kdeglobals"
            kde.write_text("[General]\nColorSchemeHash=abc\n[Colors:Window]\nBackgroundNormal=239,240,241\n")
            self.assertEqual(theme.resolve("system", env, no_portal), "light")
            self.assertEqual(theme.resolve("system", env, fake_run("(<uint32 0>,)")), "light", "0 = no preference")
            kde.write_text("[Colors:Window]\nBackgroundNormal=32,35,38\n")
            self.assertEqual(theme.resolve("system", env, fake_run(error=OSError("no gdbus"))), "dark")
            kde.write_text("[Colors:Window]\nBackgroundNormal=garbage\n")
            self.assertEqual(theme.resolve("system", env, fake_run(error=subprocess.TimeoutExpired("gdbus", 3))),
                             "dark")


class Palettes(unittest.TestCase):
    def test_same_keys(self):
        self.assertEqual(set(theme.DARK), set(theme.LIGHT))

    def test_dark_keeps_the_brand(self):
        self.assertEqual(theme.DARK["BG"], "#0f0f16")
        self.assertEqual(theme.DARK["ACCENT"], "#f97316")
        self.assertEqual(theme.LIGHT["ACCENT"], "#f97316")
        self.assertNotEqual(theme.DARK["BG"], "#000000")

    def check(self, pal, fg, bgs, minimum):
        for bg in bgs:
            ratio = theme.contrast(pal[fg], pal[bg])
            self.assertGreaterEqual(ratio, minimum, f"{fg} {pal[fg]} on {bg} {pal[bg]}: {ratio:.2f}")

    def test_contrast(self):
        surfaces = ("BG", "SIDEBAR", "TILE")
        for name, pal in theme.PALETTES.items():
            with self.subTest(name):
                for fg in ("TEXT", "MUTED", "FAINT"):          # FAINT carries the GPL credit line
                    self.check(pal, fg, surfaces + ("TILE_HI",), 4.5)
                for fg in ("GOOD", "WARN_C", "BAD"):
                    self.check(pal, fg, ("BG", "TILE"), 4.5)
                    self.check({"a": pal["ON_STATUS"], "b": pal[fg]}, "a", ("b",), 4.5)
                self.check(pal, "ON_ACCENT", ("ACCENT",), 4.5)
                self.check(pal, "ON_MARK", ("MARK",), 4.5)
                self.check(pal, "LOG_FG", ("LOG_BG",), 4.5)
                for fg in ("FOCUS", "RING", "MARK", "CONTROL"):   # focus rings and controls: 3:1
                    self.check(pal, fg, surfaces, 3.0)
                if not pal["PRIMARY_EDGE"]:                       # else the button has a dark edge
                    self.check(pal, "ACCENT", ("BG",), 3.0)
                else:
                    self.check(pal, "ON_ACCENT", ("BG", "ACCENT"), 3.0)   # tk draws the solid edge near-black


class UiModule(unittest.TestCase):
    SRC = (REPO / "installer/chaotic_installer/ui.py").read_text()

    def tearDown(self):
        ui.use_palette("dark")

    def test_use_palette(self):
        self.assertEqual(ui.use_palette("light"), "light")
        self.assertEqual(ui.BG, theme.LIGHT["BG"])
        self.assertEqual(ui.LEVEL_COLOR["ok"], theme.LIGHT["GOOD"])
        self.assertEqual(ui.use_palette("nonsense"), "dark")
        self.assertEqual(ui.TEXT, theme.DARK["TEXT"])

    def test_no_colour_literals_outside_the_palette(self):
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{6}\b", self.SRC), [])
        self.assertNotRegex(self.SRC, r"""(?:bg|fg|fill|outline)=["'](?:white|black)["']""")

    def test_no_palette_default_arguments(self):
        """A default like bg=TILE binds the colour once, at import: it would ignore the palette."""
        for line in re.findall(r"def .*", self.SRC):
            self.assertNotRegex(line, r"=\s*(?:BG|SIDEBAR|TILE|TILE_HI|TEXT|MUTED|FAINT|FOCUS)\b", line)

    def test_theme_flag(self):
        self.assertIn("--theme", self.SRC)

    def test_file_dialog_list_follows_the_palette(self):
        """tk's file list (::tk::IconList) hard-codes white/black: the wizard repaints it per palette."""
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("no display")
        try:
            w = SimpleNamespace(root=root)
            for name in ("dark", "light"):
                ui.use_palette(name)
                ui.Wizard._tk_palette(w)
                self.assertIn("::chaotic::IconColours", root.tk.eval("info class mixins ::tk::IconList"))
                root.tk.eval("::tk::IconList .cil")
                canvas = ".cil.cHull.canvas"
                self.assertEqual(root.tk.eval(f"{canvas} cget -background"), ui.TILE)
                root.tk.eval("destroy .cil")
        finally:
            root.destroy()


class PlanTheme(unittest.TestCase):
    def test_setup_args(self):
        self.assertNotIn("--theme", plan.setup_args(plan.Choices()))
        self.assertEqual(plan.setup_args(plan.Choices(theme="light"))[-2:], ["--theme", "light"])
        self.assertNotIn("--theme", plan.setup_args(plan.Choices(theme="neon")))

    def test_review_names_the_look(self):
        text = " ".join(t for _h, t in plan.review(plan.Choices(theme="system")))
        self.assertIn("Desktop Mode", text)

    def test_setup_rejects_a_bad_theme(self):
        r = subprocess.run([str(REPO / "setup.sh"), "--theme", "neon", "--dry-run"], capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--theme", r.stderr)

    def test_setup_theme_without_a_value(self):
        r = subprocess.run([str(REPO / "setup.sh"), "--dry-run", "--theme"], capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--theme must be", r.stderr)

    def test_setup_dry_run_with_a_theme_changes_nothing(self):
        with tempfile.TemporaryDirectory(prefix="ci-setup-") as d:
            env = dict(os.environ, XDG_CONFIG_HOME=d)
            args = [a for a in plan.setup_args(plan.Choices(eink=False, pixel=False, steam_shortcut=False,
                                                            theme="light")) if a != "--yes"]
            r = subprocess.run([str(REPO / "setup.sh"), *args, "--dry-run"], env=env, capture_output=True, text=True,
                               timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("chaotic_installer.theme set light", r.stdout)
            self.assertFalse((Path(d) / "chaotic").exists())


if __name__ == "__main__":
    unittest.main()
