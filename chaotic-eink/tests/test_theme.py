# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""UI theme: setting (default / persistence / fallbacks), Gaming Mode, palettes and contrast."""
from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chaotic_eink import config, menu, theme

from ._support import REPO, env

WEBUI = REPO / "chaotic_eink" / "webui"
CSS = (WEBUI / "albums" / "style.css").read_text()


@contextlib.contextmanager
def scratch():
    root = Path(tempfile.mkdtemp(prefix="chaotic-theme-"))
    (root / "config").mkdir()
    try:
        with env(CHAOTIC_EINK_HOME=str(root), XDG_CURRENT_DESKTOP="KDE", GAMESCOPE_WAYLAND_DISPLAY=None,
                 SteamGameId=None):
            yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def write_shared(value) -> None:
    path = theme.shared_theme_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


class Setting(unittest.TestCase):
    def test_default_is_dark(self):
        with scratch():
            self.assertEqual(theme.configured(), "dark")
            self.assertEqual(config.load()["ui"]["theme"], "dark")
            self.assertEqual(theme.resolve(), "dark")

    def test_persists_through_config_update(self):
        with scratch():
            for name in ("light", "system", "dark"):
                self.assertEqual(config.update({"ui": {"theme": name}})["ui"]["theme"], name)
                self.assertEqual(theme.configured(), name)
                self.assertEqual(json.loads(Path(config.paths.chaotic_config_file()).read_text())["ui"]["theme"], name)
                self.assertEqual(json.loads(theme.shared_theme_file().read_text())["theme"], name)

    def test_setting_here_writes_through_and_keeps_other_keys(self):
        with scratch():
            write_shared({"theme": "dark", "other": {"keep": 1}})
            config.update({"ui": {"theme": "light"}})
            self.assertEqual(json.loads(theme.shared_theme_file().read_text()), {"theme": "light", "other": {"keep": 1}})
            config.update({"agent": {"badge": False}})           # unrelated writes never touch it
            self.assertEqual(json.loads(theme.shared_theme_file().read_text())["theme"], "light")
            self.assertEqual([p.name for p in theme.shared_theme_file().parent.iterdir()], ["theme.json"])
            write_shared("not an object")
            self.assertTrue(theme.save_shared("system"))
            self.assertEqual(json.loads(theme.shared_theme_file().read_text()), {"theme": "system"})
            with self.assertRaises(ValueError):
                theme.save_shared("neon")

    def test_invalid_values_are_rejected_or_fall_back_to_dark(self):
        with scratch():
            for bad in ("blue", "", 1, None):
                with self.assertRaises(config.ConfigError):
                    config.update({"ui": {"theme": bad}})
            with self.assertRaises(config.ConfigError):
                config.update({"ui": {"accent": "red"}})
            config.paths.chaotic_config_file().write_text(json.dumps({"ui": {"theme": "neon"}}))
            self.assertEqual(theme.configured(), "dark")
            self.assertEqual(config.load()["ui"]["theme"], "dark")
            config.paths.chaotic_config_file().write_text("{not json")
            self.assertEqual(theme.configured(), "dark")
            self.assertEqual(theme.normalize("neon"), "dark")
            self.assertEqual(theme.resolve("neon", gaming=False), "dark")

    def test_shared_theme_file_is_the_source_of_truth(self):
        with scratch():
            write_shared({"theme": "light"})
            self.assertEqual(theme.configured(), "light")
            self.assertEqual(config.load()["ui"]["theme"], "light")
            config.update({"agent": {"badge": False}})          # unrelated writes keep following it
            self.assertEqual(theme.configured(), "light")
            config.update({"ui": {"theme": "system"}})
            self.assertEqual(theme.configured(), "system")
            # changed in another app (launcher T, Pixel Settings): it shows here too
            write_shared({"theme": "dark"})
            self.assertEqual(theme.configured(), "dark")
            self.assertEqual(config.load()["ui"]["theme"], "dark")
            # shared file missing or invalid: the local copy, else dark
            write_shared({"theme": "purple"})
            self.assertEqual(theme.configured(), "system")
            theme.shared_theme_file().unlink()
            self.assertEqual(theme.configured(), "system")
            config.paths.chaotic_config_file().write_text("{}")
            self.assertEqual(theme.configured(), "dark")

    def test_gaming_mode_is_always_dark(self):
        with scratch():
            config.update({"ui": {"theme": "light"}})
            self.assertEqual(theme.resolve(gaming=False), "light")
            self.assertEqual(theme.resolve(gaming=True), "dark")
            for gaming_env in ({"XDG_CURRENT_DESKTOP": "gamescope"}, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}):
                with env(**gaming_env):
                    self.assertTrue(theme.is_gaming_mode())
                    self.assertEqual(theme.resolve(), "dark")
            self.assertFalse(theme.is_gaming_mode())
            # Steam runs as a desktop service too: its ids alone are not Gaming Mode
            with env(SteamGameId="2190000000", SteamAppId="2457830240", SteamGamepadUI="1"):
                self.assertFalse(theme.is_gaming_mode())
                self.assertEqual(theme.resolve(), "light")

    def test_system_follows_the_desktop_else_dark(self):
        with mock.patch.object(theme, "system_scheme", return_value="light"):
            self.assertEqual(theme.resolve("system", gaming=False), "light")
            self.assertEqual(theme.resolve("system", gaming=True), "dark")
        self.assertEqual(theme.parse_portal_reply("(<uint32 1>,)\n"), "dark")
        self.assertEqual(theme.parse_portal_reply("(<<uint32 2>>,)"), "light")
        self.assertIsNone(theme.parse_portal_reply("(<uint32 0>,)"))
        self.assertIsNone(theme.parse_portal_reply("Error: no such interface"))
        self.assertEqual(theme.parse_kdeglobals("[Colors:Window]\nBackgroundNormal=32,35,38\n"), "dark")
        self.assertEqual(theme.parse_kdeglobals("[General]\nX=1\n[Colors:Window]\nBackgroundNormal=239,240,241\n"), "light")
        self.assertIsNone(theme.parse_kdeglobals("[General]\nColorSchemeHash=abc\n"))
        with mock.patch.object(theme, "_portal_scheme", return_value=None), scratch(), \
                env(XDG_CONFIG_HOME=tempfile.gettempdir() + "/chaotic-theme-none"):
            self.assertEqual(theme.system_scheme(), "dark")
        with mock.patch.object(theme.subprocess, "run", side_effect=OSError("no gdbus")):
            self.assertIsNone(theme._portal_scheme())

    def test_next_theme_cycles(self):
        self.assertEqual([theme.next_theme(t) for t in theme.THEMES], ["light", "system", "dark"])
        self.assertEqual(theme.next_theme("bogus"), "light")


class MenuPalette(unittest.TestCase):
    def test_light_is_the_original_look(self):
        self.assertEqual(theme.MENU_PALETTES["light"], {
            "bg": "#f2f0e8", "title_fg": "#000000", "list_bg": "#ffffff", "list_fg": "#000000",
            "select_bg": "#1c1c1c", "select_fg": "#ffffff", "status_fg": "#444444", "attention_fg": "#000000"})

    def test_dark_contrast(self):
        p = theme.MENU_PALETTES["dark"]
        self.assertLess(theme.relative_luminance(p["bg"]), 0.02)
        self.assertNotEqual(p["bg"].lower(), "#000000")
        for fg, bg in (("title_fg", "bg"), ("list_fg", "list_bg"), ("select_fg", "select_bg"), ("status_fg", "bg"),
                       ("attention_fg", "list_bg")):
            self.assertGreaterEqual(theme.contrast(p[fg], p[bg]), 4.5, (fg, bg))
        # the controller cursor (selection bar) must stand out from the rows around it
        self.assertGreaterEqual(theme.contrast(p["select_bg"], p["list_bg"]), 3.0)
        self.assertEqual(p["select_bg"], "#f97316")   # brand orange

    def test_menu_source_has_no_colour_literals(self):
        source = (REPO / "chaotic_eink" / "menu.py").read_text()
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{6}\b", source), [])

    def test_settings_theme_row_saves_and_recolours(self):
        from .test_menu_shortcut_install import FakeClient, select
        client = FakeClient()
        seen = []
        with env(CHAOTIC_EINK_UPSTREAM_DIR=str(REPO / "upstream"), XDG_CURRENT_DESKTOP="KDE",
                 GAMESCOPE_WAYLAND_DISPLAY=None):
            model = menu.MenuModel(client, runner=lambda fn: fn(), labels=menu.Labels("en"), home=Path(tempfile.gettempdir()))
            model.on_theme = seen.append
            select(model, "Settings")
            row = next(r.label for r in model.page.rows if r.label.startswith("Theme"))
            self.assertEqual(row, "Theme: dark (dark / light / system)")
            client.run_job = lambda method, args, kwargs, wait_sec=180: (
                client.jobs.append((method, list(args))) or {"state": "done", "result": {"ui": {"theme": "light"}}})
            select(model, "Theme")
        self.assertEqual(client.jobs[-1], ("chaotic_set_config", [{"ui": {"theme": "light"}}]))
        self.assertEqual(seen, ["light"])

    def test_settings_theme_row_is_not_saved_in_gaming_mode(self):
        from .test_menu_shortcut_install import FakeClient, select
        client = FakeClient()
        seen = []
        with env(CHAOTIC_EINK_UPSTREAM_DIR=str(REPO / "upstream"), XDG_CURRENT_DESKTOP="gamescope",
                 GAMESCOPE_WAYLAND_DISPLAY=None):
            model = menu.MenuModel(client, runner=lambda fn: fn(), labels=menu.Labels("en"), home=Path(tempfile.gettempdir()))
            model.on_theme = seen.append
            select(model, "Settings")
            before = list(client.jobs)
            select(model, "Theme")
        self.assertEqual(client.jobs, before)
        self.assertEqual(seen, [])
        self.assertIn("Gaming Mode", model.status)


def css_block(selector_regex: str) -> dict:
    match = re.search(selector_regex + r"\s*\{([^}]*)\}", CSS)
    assert match, selector_regex
    return dict(re.findall(r"--([\w-]+):\s*([^;]+);", match.group(1)))


class AlbumsCss(unittest.TestCase):
    DARK = css_block(r"(?m)^:root")
    LIGHT = css_block(r':root\[data-theme="light"\]')
    SYSTEM = css_block(r'\s:root\[data-theme="system"\]')

    def test_light_and_system_light_are_identical(self):
        self.assertEqual(self.LIGHT, self.SYSTEM)
        self.assertIn('@media (prefers-color-scheme: light)', CSS)
        self.assertEqual(set(self.LIGHT) - {"color-scheme"}, set(self.DARK) - {"paper", "panel-black"})

    def test_contrast_both_themes(self):
        for name, p in (("dark", self.DARK), ("light", self.LIGHT)):
            with self.subTest(theme=name):
                pairs = [("text", s) for s in ("bg", "side", "tile", "tile-hi", "drop-over")]
                pairs += [("muted", s) for s in ("bg", "side", "tile", "tile-hi")]
                pairs += [("faint", "side"), ("faint", "tile-hi"), ("on-accent", "accent"), ("danger-fg", "danger-bg")]
                for fg, bg in pairs:
                    self.assertGreaterEqual(theme.contrast(p[fg], p[bg]), 4.5, (name, fg, bg))
                for bg in ("bg", "side", "tile", "tile-hi"):      # focus ring / selection outline
                    self.assertGreaterEqual(theme.contrast(p["focus"], p[bg]), 3.0, (name, "focus", bg))
                self.assertEqual(p["accent"], "#f97316")

    def test_dark_look_is_kept(self):
        for key, value in {"bg": "#0f0f16", "side": "#13131c", "tile": "#1a1a24", "text": "#f5f5f4",
                           "accent": "#f97316", "focus": "#f97316"}.items():
            self.assertEqual(self.DARK[key], value)

    def test_panel_content_is_never_themed(self):
        self.assertEqual(self.DARK["paper"], "#f2f0e8")
        self.assertEqual(self.DARK["panel-black"], "#000000")
        self.assertNotIn("paper", self.LIGHT)
        self.assertNotIn("panel-black", self.LIGHT)
        self.assertRegex(CSS, r"\.eink \{[^}]*background: var\(--paper\)")
        self.assertRegex(CSS, r"\.pixel \{[^}]*background: var\(--panel-black\)")
        self.assertNotRegex(CSS, r"filter:\s*(invert|grayscale|hue-rotate)")
        self.assertNotIn("mix-blend-mode", CSS)

    def test_no_colour_literals_outside_the_tokens(self):
        rules = CSS.split("@media (prefers-color-scheme: light)", 1)[1].split("}\n}\n", 1)[1]
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", rules), [])
        script = (WEBUI / "albums" / "app.js").read_text()
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{6}\b|rgba?\(", script), [])

    def test_page_gets_the_theme_in_its_markup(self):
        from chaotic_eink import daemon
        html = (WEBUI / "albums" / "index.html").read_text()
        with scratch():
            self.assertIn('<html lang="en" data-theme="dark">', daemon.themed_page(html))
            config.update({"ui": {"theme": "light"}})
            self.assertIn('data-theme="light"', daemon.themed_page(html))
            self.assertIn('data-theme="system"', daemon.themed_page(html, "system"))
            self.assertIn('data-theme="dark"', daemon.themed_page(html, "dark"))
            self.assertIn('data-theme="light"', daemon.themed_page(html, '"><script>'))
            self.assertNotIn("<script>", daemon.themed_page(html, '"><script>').split("<body>")[0])

    def test_qml_window_has_a_light_background(self):
        qml = (WEBUI / "Main.qml").read_text()
        self.assertIn('"--theme=light"', qml)
        self.assertIn(self.LIGHT["bg"], qml)
        self.assertIn(self.DARK["bg"], qml)
        self.assertIn("backgroundColor: win.color", qml)


class AlbumWindowTheme(unittest.TestCase):
    def _print(self, **values):
        from chaotic_eink import launcher
        out = io.StringIO()
        with env(**values), mock.patch.object(launcher.shutil, "which", lambda name: "/usr/bin/" + name), \
                contextlib.redirect_stdout(out):
            launcher.open_albums_window(["--print"])
        return out.getvalue()

    def test_url_and_window_carry_the_theme(self):
        with scratch():
            config.update({"ui": {"theme": "light"}})
            line = self._print()
            self.assertIn("--theme=light", line)
            self.assertTrue(line.strip().endswith("/ui/albums/?theme=light"), line)
            line = self._print(XDG_CURRENT_DESKTOP="gamescope")
            self.assertIn("--fullscreen", line)
            self.assertIn("--theme=dark", line)
            self.assertTrue(line.strip().endswith("?theme=dark"), line)
            # started from the desktop Steam client: Steam's ids are set, but this is not Gaming Mode
            line = self._print(SteamGameId="2457830240", SteamAppId="2457830240")
            self.assertNotIn("--fullscreen", line)
            self.assertIn("--theme=light", line)
            config.update({"ui": {"theme": "system"}})
            with mock.patch.object(theme, "system_scheme", return_value="light"):
                line = self._print()
            self.assertIn("--theme=light", line)
            self.assertTrue(line.strip().endswith("?theme=system"), line)


class SharedFileReads(unittest.TestCase):
    """The shared file is read capped, non-blocking, never through a symlink."""

    def test_fifo_symlink_and_oversized_files_read_as_missing(self):
        import os
        import time
        with scratch():
            path = theme.shared_theme_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            os.mkfifo(path)
            started = time.monotonic()
            self.assertIsNone(theme.shared_setting(), "a FIFO never blocks the reader")
            self.assertLess(time.monotonic() - started, 1)
            path.unlink()
            real = path.parent / "real.json"
            real.write_text('{"theme": "light"}')
            path.symlink_to(real)
            self.assertIsNone(theme.shared_setting())
            path.unlink()
            path.write_text('{"theme": "light", "pad": "' + "x" * 5000 + '"}')
            self.assertIsNone(theme.shared_setting())
            path.write_text('{"theme": "light"}')
            self.assertEqual(theme.shared_setting(), "light")


if __name__ == "__main__":
    unittest.main()
