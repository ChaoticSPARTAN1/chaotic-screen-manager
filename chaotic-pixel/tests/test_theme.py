# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Dark / light / system look: the ui_theme setting, its resolution, the launcher URL and the CSS palette."""

from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import _util
from chaotic_pixel.core.config import Config, SETTINGS_SCHEMA
from chaotic_pixel.core.schema import SchemaError
from chaotic_pixel.core.spawn import FakeRunner, Result
from chaotic_pixel.ops import screens as screen_ops
from chaotic_pixel.paths import Paths
from chaotic_pixel.ui import launch, theme

WEB = _util.SRC / "chaotic_pixel/ui/web"
CSS = (WEB / "style.css").read_text()


def _vars(block: str) -> dict:
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{3,6})", block))


def _palettes() -> dict:
    dark = _vars(re.search(r":root\s*\{(.*?)\}", CSS, re.S).group(1))
    light = _vars(re.search(r':root\[data-theme="light"\]\s*\{(.*?)\}', CSS, re.S).group(1))
    return {"dark": dark, "light": {**dark, **light}}


def _lum(h: str) -> float:
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class SettingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _util.mkdtemp(self)
        self.path = self.tmp / "config.json"

    def test_default_is_dark_and_enum(self):
        self.assertEqual(Config(self.path).settings["ui_theme"], "dark")
        self.assertEqual(SETTINGS_SCHEMA["properties"]["ui_theme"]["enum"], ["dark", "light", "system"])

    def test_persists(self):
        cfg = Config(self.path)
        cfg.update_settings({"ui_theme": "light"})
        self.assertEqual(Config(self.path).settings["ui_theme"], "light")
        self.assertEqual(theme.read_setting(self.path), "light")
        cfg.update_settings({"ui_theme": "system"})
        self.assertEqual(theme.read_setting(self.path), "system")

    def test_invalid_patch_rejected_and_kept(self):
        cfg = Config(self.path)
        cfg.update_settings({"ui_theme": "light"})
        with self.assertRaises(SchemaError):
            cfg.update_settings({"ui_theme": "neon"})
        self.assertEqual(Config(self.path).settings["ui_theme"], "light")

    def test_invalid_stored_value_falls_back_to_dark_keeping_the_rest(self):
        self.path.write_text(json.dumps({"brightness": 40, "settings": {"ui_theme": "neon", "time_format": "24h"}}))
        cfg = Config(self.path)
        self.assertEqual(cfg.settings["ui_theme"], "dark")
        self.assertEqual(cfg.settings["time_format"], "24h")
        self.assertEqual(cfg.get("brightness"), 40)
        self.assertEqual(list(self.tmp.glob("config.json.broken-*")), [])
        self.assertEqual(theme.read_setting(self.path), "dark")

    def test_read_setting_missing_or_broken(self):
        self.assertEqual(theme.read_setting(self.tmp / "nope.json"), "dark")
        (self.tmp / "bad.json").write_text("{not json")
        self.assertEqual(theme.read_setting(self.tmp / "bad.json"), "dark")
        (self.tmp / "list.json").write_text("[1]")
        self.assertEqual(theme.read_setting(self.tmp / "list.json"), "dark")


class SharedFileTests(unittest.TestCase):
    """One look for every Chaotic app: the shared theme.json is read first and written through."""

    def setUp(self):
        self.tmp = _util.mkdtemp(self)
        self.path = self.tmp / "config.json"
        self.shared = self.tmp / "xdg" / "chaotic" / "theme.json"

    def _app(self):
        return SimpleNamespace(config=Config(self.path), paths=SimpleNamespace(shared_theme_file=self.shared),
                               providers={}, scheduler=mock.Mock())

    def test_shared_file_wins_then_own_copy_then_dark(self):
        Config(self.path).update_settings({"ui_theme": "light"})
        self.assertEqual(theme.read_setting(self.path, self.shared), "light")      # no shared file yet
        self.shared.parent.mkdir(parents=True)
        self.shared.write_text(json.dumps({"theme": "system"}))
        self.assertEqual(theme.read_setting(self.path, self.shared), "system")
        self.shared.write_text(json.dumps({"theme": "neon"}))
        self.assertEqual(theme.read_setting(self.path, self.shared), "light")
        self.shared.write_text("{broken")
        self.assertEqual(theme.read_setting(self.tmp / "none.json", self.shared), "dark")

    def test_save_shared_is_atomic_and_keeps_other_keys(self):
        self.assertTrue(theme.save_shared("light", self.shared))
        self.assertEqual(json.loads(self.shared.read_text()), {"theme": "light"})
        self.shared.write_text(json.dumps({"theme": "dark", "other": [1]}))
        self.assertTrue(theme.save_shared("system", self.shared))
        self.assertEqual(json.loads(self.shared.read_text()), {"theme": "system", "other": [1]})
        self.assertEqual([p.name for p in self.shared.parent.iterdir()], ["theme.json"])
        with self.assertRaises(ValueError):
            theme.save_shared("neon", self.shared)
        (self.tmp / "a-file").write_text("")
        self.assertFalse(theme.save_shared("dark", self.tmp / "a-file" / "chaotic" / "theme.json"))

    def test_settings_ops_read_and_write_through(self):
        app = self._app()
        self.assertEqual(screen_ops.get_settings(app, {})["settings"]["ui_theme"], "dark")
        out = screen_ops.update_settings(app, {"patch": {"ui_theme": "light"}})
        self.assertEqual(out["settings"]["ui_theme"], "light")
        self.assertEqual(json.loads(self.shared.read_text())["theme"], "light")
        # changed in another app (launcher T, E-Ink menu): this app shows it
        self.shared.write_text(json.dumps({"theme": "system", "keep": True}))
        self.assertEqual(screen_ops.get_settings(app, {})["settings"]["ui_theme"], "system")
        # unrelated settings never touch the shared look
        out = screen_ops.update_settings(app, {"patch": {"time_format": "24h"}})
        self.assertEqual(out["settings"]["ui_theme"], "system")
        self.assertEqual(json.loads(self.shared.read_text()), {"theme": "system", "keep": True})
        screen_ops.update_settings(app, {"patch": {"ui_theme": "dark"}})
        self.assertEqual(json.loads(self.shared.read_text()), {"theme": "dark", "keep": True})
        self.assertEqual(theme.read_setting(self.path, self.shared), "dark")

    def test_paths_shared_theme_file(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp), "XDG_CONFIG_HOME": str(self.tmp / "cfg")}, clear=False):
            os.environ.pop("CHAOTIC_PIXEL_HOME", None)
            self.assertEqual(Paths.from_env().shared_theme_file, self.tmp / "cfg" / "chaotic" / "theme.json")
        with mock.patch.dict(os.environ, {"CHAOTIC_PIXEL_HOME": str(self.tmp / "dev")}):
            self.assertEqual(Paths.from_env().shared_theme_file, self.tmp / "dev" / "config" / "chaotic-shared" / "theme.json")


def _run(stdout="", code=0, exc=None, timed_out=False):
    def answer(argv, _input):
        if exc:
            raise exc
        return Result(code, stdout.encode(), timed_out=timed_out)
    return FakeRunner(script={("gdbus",): answer})


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _util.mkdtemp(self)
        self.env = {"HOME": str(self.tmp), "XDG_CONFIG_HOME": str(self.tmp)}

    def test_plain_values(self):
        for v in ("dark", "light"):
            self.assertEqual(theme.resolve(v, self.env, _run(exc=AssertionError("no portal call"))), v)
        for bad in (None, "", "neon", 3, "DARK"):
            self.assertEqual(theme.normalize(bad), "dark")
            self.assertEqual(theme.resolve(bad, self.env), "dark")

    def test_gaming_mode_forces_dark(self):
        for extra in ({"XDG_CURRENT_DESKTOP": "gamescope"}, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}):
            env = {**self.env, **extra}
            self.assertTrue(theme.gaming_mode(env))
            self.assertEqual(theme.resolve("light", env), "dark")
            self.assertEqual(theme.resolve("system", env, _run("(<uint32 2>,)\n")), "dark")
        self.assertFalse(theme.gaming_mode({"XDG_CURRENT_DESKTOP": "KDE", "SteamAppId": "123"}))
        # Steam runs as a desktop service here: its variables alone are not Gaming Mode
        self.assertFalse(theme.gaming_mode({"XDG_CURRENT_DESKTOP": "KDE", "SteamGamepadUI": "1", "SteamGameId": "9"}))
        self.assertEqual(theme.resolve("light", {**self.env, "SteamGamepadUI": "1"}), "light")

    def test_system_portal(self):
        self.assertEqual(theme.resolve("system", self.env, _run("(<uint32 1>,)\n")), "dark")
        self.assertEqual(theme.resolve("system", self.env, _run("(<<uint32 2>>,)\n")), "light")

    def test_system_falls_back_to_kdeglobals_then_dark(self):
        no_pref = _run("(<uint32 0>,)\n")
        self.assertEqual(theme.resolve("system", self.env, no_pref), "dark")      # nothing at all
        kg = self.tmp / "kdeglobals"
        kg.write_text("[General]\nColorSchemeHash=x\n\n[Colors:Window]\nBackgroundAlternate=1,2,3\n"
                      "BackgroundNormal=239,240,241\n\n[Colors:View]\nBackgroundNormal=20,20,20\n")
        self.assertEqual(theme.resolve("system", self.env, no_pref), "light")
        kg.write_text("[Colors:Window]\nBackgroundNormal=32,35,38\n")
        self.assertEqual(theme.resolve("system", self.env, _run(code=1)), "dark")
        kg.write_text("[Colors:View]\nBackgroundNormal=239,240,241\n")
        self.assertEqual(theme.resolve("system", self.env, _run(exc=OSError("no gdbus"))), "dark")
        kg.write_text("[Colors:Window]\nBackgroundNormal=255,255,255\n")
        self.assertEqual(theme.resolve("system", self.env, _run(code=124, timed_out=True)), "light")

    def test_portal_call_has_a_timeout(self):
        fake = _run("(<uint32 1>,)")
        theme.system_scheme(self.env, fake)
        self.assertEqual(fake.calls, [theme.PORTAL_CMD])
        self.assertIn("--timeout", fake.calls[0])


class LaunchTests(unittest.TestCase):
    def test_themed_url(self):
        self.assertEqual(launch.themed_url("http://127.0.0.1:39152/ui/", "light", False),
                         "http://127.0.0.1:39152/ui/?theme=light")
        self.assertEqual(launch.themed_url("http://127.0.0.1:39152/ui/?nosse&theme=light#home", "dark", True),
                         "http://127.0.0.1:39152/ui/?nosse=&theme=dark&gaming=1#home")

    def test_qml_gets_window_colour_and_url_last(self):
        cands = dict(launch.candidates("http://x/ui/?theme=light", Path("/nonexistent"), "light"))
        if "qml" in cands:
            self.assertEqual(cands["qml"][-2:], ["--window-color=#f4f4f8", "http://x/ui/?theme=light"])
        for kind, cmd in cands.items():
            self.assertTrue(any("theme=light" in a for a in cmd), kind)

    def test_window_colour_matches_css_bg(self):
        pal = _palettes()
        for look in ("dark", "light"):
            self.assertEqual(theme.WINDOW_COLOR[look].lower(), pal[look]["bg"].lower())
        qml = (_util.SRC / "chaotic_pixel/ui/shell/Main.qml").read_text()
        self.assertIn('argValue("--window-color=", "#0b0b10")', qml)
        self.assertIn("backgroundColor: win.color", qml)


class PaletteTests(unittest.TestCase):
    def test_light_blocks_identical(self):
        light = re.search(r':root\[data-theme="light"\]\s*\{(.*?)\}', CSS, re.S).group(1)
        system = re.search(r'@media \(prefers-color-scheme: light\)\s*\{\s*:root\[data-theme="system"\]\s*\{(.*?)\}',
                           CSS, re.S).group(1)
        self.assertEqual(light.split(), system.split())
        self.assertIn("color-scheme: light", light)
        self.assertNotIn(":not(", CSS, "dark is the default, not an exception to the OS look")

    def test_contrast(self):
        text = [("fg", "bg"), ("fg", "panel"), ("fg", "panel2"), ("dim", "bg"), ("dim", "panel"), ("dim", "panel2"),
                ("good", "panel"), ("good", "panel2"), ("warn", "panel"), ("warn", "panel2"), ("bad", "panel"),
                ("bad", "panel2"), ("on-accent", "accent"), ("banner-fg", "banner-bg")]
        ui = [("focus", "bg"), ("focus", "panel"), ("focus", "panel2"), ("edge", "panel"), ("edge", "bg"),
              ("accent", "panel"), ("bad", "panel")]
        for look, pal in _palettes().items():
            for fg, bg in text:
                self.assertGreaterEqual(contrast(pal[fg], pal[bg]), 4.5, f"{look}: {fg} on {bg}")
            for fg, bg in ui:
                self.assertGreaterEqual(contrast(pal[fg], pal[bg]), 3.0, f"{look}: {fg} against {bg}")

    def test_no_colour_literals_outside_the_tokens(self):
        body = CSS[CSS.index("* { box-sizing"):]
        literals = re.findall(r"#[0-9a-fA-F]{3,8}\b", body)
        self.assertEqual(set(literals), {"#000"}, "only the LED preview background is a literal")

    def test_panel_previews_are_not_recoloured(self):
        for sel in (r"\.preview\s*\{", r"\.thumbs img\s*\{"):
            rule = CSS[re.search(sel, CSS).start():]
            rule = rule[:rule.index("}")]
            self.assertIn("background: #000", rule)
            self.assertIn("var(--frame)", rule)
            self.assertIn("filter: none", rule)
        self.assertEqual({v.strip() for v in re.findall(r"\bfilter:\s*([^;}]+)", CSS)}, {"none"},
                         "nothing is filtered (no invert / hue-rotate)")

    def test_page_wiring(self):
        html = (WEB / "index.html").read_text()
        head = html[:html.index("</head>")]
        self.assertLess(head.index('src="theme.js"'), head.index('href="style.css"'))
        tjs = (WEB / "theme.js").read_text()
        self.assertNotRegex(tjs, r"fetch|XMLHttpRequest|EventSource")
        js = (WEB / "app.js").read_text()
        self.assertIn('sel("ui_theme", THEMES', js)
        self.assertIn('QUERY.get("gaming") === "1"', js)
        self.assertRegex(js, r"if \(r\.ok\) \{ shownTheme = \(r\.settings \|\| \{\}\)\.ui_theme; applyTheme\(shownTheme\)")

    def test_gaming_query_forces_dark_before_paint(self):
        tjs = (WEB / "theme.js").read_text()
        self.assertIn('query.get("gaming") === "1" ? "dark" : query.get("theme")', tjs)

    def test_look_change_rewrites_the_stale_theme_query(self):
        js = (WEB / "app.js").read_text()
        apply = js[js.index("function applyTheme"):js.index("async function loadTheme")]
        self.assertIn('url.searchParams.set("theme", t)', apply)
        self.assertIn("history.replaceState(", apply)
        self.assertLess(apply.index("if (GAMING)"), apply.index("history.replaceState("))

    def test_gaming_mode_does_not_save_the_look(self):
        js = (WEB / "app.js").read_text()
        self.assertIn("if (GAMING) el.disabled = true;", js)
        save = js[js.index("async function saveSettings"):]
        save = save[:save.index("\n}\n")]
        self.assertIn("if (el.disabled) continue;", save)
        self.assertIn('el.dataset.key === "ui_theme" && el.value === shownTheme', save)


if __name__ == "__main__":
    unittest.main()
