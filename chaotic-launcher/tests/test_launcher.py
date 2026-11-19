# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Chaotic launcher tests: navigation, env scrubbing, status text, art, and the Steam shortcut
against scratch Steam roots only (never the real one, never a running Steam)."""
from __future__ import annotations

import json
import os
import shutil
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from unittest import mock

from chaotic_launcher import art, faceplates, hub, placeholder, status, steam_shortcut as ss, theme


def _vdf_with(entries: list[list]) -> bytes:
    return ss.serialize([(0x00, "shortcuts", [(0x00, str(i), e) for i, e in enumerate(entries)])])


OTHER = [(0x02, "appid", -123456), (0x01, "AppName", "Some Game"), (0x01, "Exe", '"/opt/game"'),
         (0x02, "LastPlayTime", 1700000000), (0x00, "tags", [(0x01, "0", "fav")])]


class ModelTests(unittest.TestCase):
    def test_navigation_and_actions(self):
        m = hub.HubModel(hub.default_tiles())
        self.assertEqual(m.current.id, "eink")
        self.assertIsNone(m.handle("left"))
        self.assertEqual(m.handle("right"), "moved")
        self.assertEqual(m.current.id, "pixel")
        self.assertEqual(m.handle("down"), "moved")          # one row: down acts like right
        self.assertEqual(m.current.id, "photos")
        self.assertIsNone(m.handle("right"))
        self.assertEqual(m.handle("activate"), "open:photos")
        self.assertEqual(m.handle("up"), "moved")
        self.assertEqual(m.handle("back"), "quit")
        self.assertIsNone(m.handle("bogus"))

    def test_focus_clamped(self):
        self.assertEqual(hub.HubModel(hub.default_tiles(), 9).focus, len(hub.default_tiles()) - 1)
        self.assertEqual(hub.HubModel(hub.default_tiles(), -3).focus, 0)

    def test_tiles_open_each_apps_own_entry_point(self):
        tiles = {t.id: t for t in hub.default_tiles()}
        self.assertEqual((tiles["eink"].wrapper, tiles["eink"].args), ("chaotic-eink-app", ["--menu"]))
        self.assertEqual((tiles["pixel"].wrapper, tiles["pixel"].args), ("chaotic-pixel-app", []))
        self.assertEqual((tiles["photos"].wrapper, tiles["photos"].args), ("chaotic-eink-app", ["--albums"]))

    def test_child_env_drops_steam_ids_and_preload(self):
        env = hub.child_env({"SteamAppId": "1", "SteamGameId": "2", "SteamOverlayGameId": "3",
                             "LD_PRELOAD": "x.so", "PYTHONPATH": "/p", "HOME": "/h", "DISPLAY": ":0"})
        self.assertEqual(env, {"HOME": "/h", "DISPLAY": ":0"})

    def test_fullscreen_rules(self):
        self.assertTrue(hub.want_fullscreen([], {"SteamGameId": "2190000000"}))
        self.assertTrue(hub.want_fullscreen([], {"XDG_CURRENT_DESKTOP": "gamescope"}))
        self.assertFalse(hub.want_fullscreen([], {"XDG_CURRENT_DESKTOP": "KDE"}))
        self.assertFalse(hub.want_fullscreen([], {"SteamAppId": "0"}))
        self.assertFalse(hub.want_fullscreen(["--windowed"], {"SteamGameId": "5"}))
        self.assertTrue(hub.want_fullscreen(["--fullscreen"], {}))

    def test_focus_persists(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d, mock.patch.dict(os.environ, {"XDG_STATE_HOME": d}):
            self.assertEqual(hub.load_focus(Path(d)), 0)
            hub.save_focus(Path(d), "pixel")
            self.assertEqual(hub.load_focus(Path(d)), 1)


class FaceplateTests(unittest.TestCase):
    def test_grid(self):
        self.assertEqual([faceplates.grid(n) for n in (1, 2, 3, 4, 5, 6, 7, 9)],
                         [(1, 1), (2, 1), (3, 1), (2, 2), (3, 2), (3, 2), (4, 2), (4, 3)])

    def test_dropin_adds_a_third_screen_in_order(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d}):
            folder = Path(d) / "chaotic-launcher/faceplates.d"
            folder.mkdir(parents=True)
            (folder / "pvm.json").write_text(json.dumps({
                "id": "pvm", "title": "pvm", "exec": ["chaotic-pvm-app", "--menu"], "order": 15,
                "status_url": "http://127.0.0.1:1/v1/status", "screen_bg": "#000000"}))
            (folder / "broken.json").write_text("{nope")
            (folder / "noid.json").write_text(json.dumps({"title": "x"}))
            tiles = faceplates.load(Path(d))
        self.assertEqual([t.id for t in tiles], ["eink", "pvm", "pixel", "photos"])
        pvm = tiles[1]
        self.assertEqual((pvm.title, pvm.wrapper, pvm.args, pvm.kind), ("PVM", "chaotic-pvm-app", ["--menu"], "generic"))

    def test_dropin_can_hide_or_replace_a_builtin(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d}):
            folder = Path(d) / "chaotic-launcher/faceplates.d"
            folder.mkdir(parents=True)
            (folder / "pixel.json").write_text(json.dumps({"id": "pixel", "title": "Pixel", "hidden": True}))
            self.assertEqual([t.id for t in faceplates.load(Path(d))], ["eink", "photos"])

    def test_absolute_exec_and_install_check(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d:
            exe = Path(d) / "app"
            exe.write_text("#!/bin/sh\n")
            tile = faceplates.Tile("x", "X", [str(exe)])
            self.assertFalse(tile.installed(Path("/nonexistent")))
            exe.chmod(0o755)
            self.assertTrue(tile.installed(Path("/nonexistent")))
            self.assertFalse(faceplates.Tile("y", "Y", []).installed(Path(d)))

    def test_generic_status(self):
        self.assertEqual(status.describe("generic", None), ("Service not running", "off"))
        self.assertEqual(status.describe("generic", {"connected": True, "status_text": "CRT warm"}), ("CRT warm", "ok"))
        self.assertEqual(status.describe("generic", {"connected": False}), ("Not connected", "warn"))
        self.assertEqual(status.describe("generic", None, has_url=False), ("Ready", "ok"))

    def test_grid_navigation_with_four_screens(self):
        tiles = [faceplates.Tile(str(i), str(i), ["x"]) for i in range(4)]     # 2 x 2
        m = hub.HubModel(tiles)
        self.assertEqual(m.handle("down"), "moved")
        self.assertEqual(m.focus, 2)
        self.assertIsNone(m.handle("down"))
        self.assertEqual(m.handle("right"), "moved")
        self.assertEqual(m.focus, 3)
        self.assertEqual(m.handle("up"), "moved")
        self.assertEqual(m.focus, 1)
        self.assertEqual(m.handle("left"), "moved")
        self.assertEqual(m.focus, 0)

    def test_three_screens_in_one_row(self):
        m = hub.HubModel([faceplates.Tile(str(i), str(i), ["x"]) for i in range(3)])
        self.assertEqual((m.cols, m.rows), (3, 1))
        m.handle("down"); m.handle("down")
        self.assertEqual(m.focus, 2)


class ScaleTests(unittest.TestCase):
    def test_best_scale_fits_and_is_largest(self):
        for w, h, mw, mh in ((648, 480, 470, 342), (64, 54, 470, 342), (128, 108, 470, 342), (648, 480, 1000, 900)):
            up, down = hub.best_scale(w, h, mw, mh)
            self.assertLessEqual(w * up / down, mw)
            self.assertLessEqual(h * up / down, mh)
        self.assertEqual(hub.best_scale(648, 480, 470, 342), (2, 3))
        self.assertEqual(hub.best_scale(64, 54, 470, 342), (6, 1))
        self.assertEqual(hub.best_scale(0, 5, 10, 10), (1, 1))


class StatusTextTests(unittest.TestCase):
    def test_eink(self):
        self.assertEqual(status.describe_eink(None), ("Service not running", "off"))
        self.assertEqual(status.describe_eink({"owner": "stock"})[1], "warn")
        self.assertEqual(status.describe_eink({"owner": "chaotic", "connected": False}),
                         ("Panel not connected", "warn"))
        self.assertEqual(status.describe_eink({"owner": "chaotic", "connected": True,
                                               "badge": {"state": "working", "provider": "Claude"}}),
                         ("Connected  ·  Claude working", "ok"))
        self.assertEqual(status.describe_eink({"owner": "chaotic", "connected": True, "badge": {}}),
                         ("Connected", "ok"))

    def test_pixel(self):
        self.assertEqual(status.describe_pixel(None)[1], "off")
        self.assertEqual(status.describe_pixel({"owner": "chaotic", "connected": False}),
                         ("Not plugged in", "warn"))
        line, level = status.describe_pixel({"owner": "chaotic", "connected": True, "screen": "dashboard",
                                             "view": {"badge": {"state": "needs_input", "source": "codex"}}})
        self.assertEqual((line, level), ("Connected  ·  Dashboard  ·  Codex needs you", "ok"))


class ArtTests(unittest.TestCase):
    def test_every_size_is_valid_svg_of_the_right_size(self):
        out = art.render_all()
        self.assertEqual(set(out), {"p", "", "_hero", "_logo", "_icon"})
        for suffix, (w, h, svg) in out.items():
            root = ET.fromstring(svg)
            self.assertEqual((root.get("width"), root.get("height")), (str(w), str(h)), suffix)

    def test_hero_has_no_title_and_keeps_logo_side_clear(self):
        _w, _h, svg = art.render_all()["_hero"]
        self.assertNotIn("CHAOTIC", svg)
        self.assertNotIn("SCREEN MANAGER", svg)
        for name, (x0, _y0, _x1, _y1) in art.layout_boxes("_hero").items():
            self.assertGreater(x0, 1920 * 0.55, name)

    def test_no_two_elements_overlap_and_all_keep_a_margin(self):
        """laid out nice, no overlapping stuff."""
        for suffix, (w, h, _o) in art.SIZES.items():
            boxes = art.layout_boxes(suffix)
            margin = 0.02 * min(w, h)
            for name, (x0, y0, x1, y1) in boxes.items():
                self.assertTrue(x0 >= margin and y0 >= margin and x1 <= w - margin and y1 <= h - margin,
                                f"{suffix!r}:{name} too close to the edge {boxes[name]}")
            names = sorted(boxes)
            gap = 0.02 * min(w, h)
            for i, a in enumerate(names):
                for b in names[i + 1:]:
                    ax0, ay0, ax1, ay1 = boxes[a]
                    bx0, by0, bx1, by1 = boxes[b]
                    apart = ax1 + gap <= bx0 or bx1 + gap <= ax0 or ay1 + gap <= by0 or by1 + gap <= ay0
                    self.assertTrue(apart, f"{suffix!r}: {a} and {b} overlap or touch")

    def test_says_screen_manager(self):
        for suffix in ("p", "", "_logo"):
            self.assertIn("SCREEN MANAGER", art.render_all()[suffix][2])

    def test_logo_is_transparent(self):
        self.assertNotIn('fill="url(#glow)"', art.logo())

    @unittest.skipUnless(shutil.which("rsvg-convert"), "rsvg-convert not installed")
    def test_renders(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d:
            made = ss.write_art(Path(d), 2999999999)
            self.assertEqual(sorted(made), sorted(ss.art_names(2999999999)))
            for name in made:
                self.assertEqual((Path(d) / name).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


class PlaceholderTests(unittest.TestCase):
    """The flower shown on tiles that have no preview yet."""

    def test_each_builtin_screen_gets_its_own_style_and_caption(self):
        styles = {t.id: placeholder.style_for(t.id, t.kind) for t in faceplates.builtins()}
        self.assertEqual(styles, {"eink": "eink", "pixel": "pixel", "photos": "color"})
        self.assertEqual(placeholder.caption_for("photos"), "Make your first album")
        self.assertTrue(placeholder.caption_for("pvm"))

    def test_svg_flowers_are_valid_opaque_and_sized(self):
        for style in ("eink", "color"):
            with self.subTest(style=style):
                root = ET.fromstring(placeholder.flower_svg(style, 300, 340, "#0f0f16"))
                self.assertEqual((root.get("width"), root.get("height")), ("300", "340"))
                first = root.find("{http://www.w3.org/2000/svg}rect")
                self.assertIsNotNone(first, "a full background rect: Tk photos cannot blend alpha")

    def test_pixel_sprite_fills_the_led_grid_on_the_tile_colour(self):
        rows = placeholder.pixel_rows("#06060a")
        self.assertEqual((len(rows), {len(r) for r in rows}), (placeholder.PIXEL_H, {placeholder.PIXEL_W}))
        flat = [c for r in rows for c in r]
        self.assertEqual(flat[0], "#06060a", "unlit LEDs match the tile")
        self.assertGreater(len(set(flat)), 20, "a real picture, not a blank grid")


class ThemeTests(unittest.TestCase):
    """The dark / light / system look: setting, resolution and the palettes' contrast."""

    def _env(self, d):
        return {"HOME": d, "XDG_CONFIG_HOME": str(Path(d) / "cfg")}

    def test_default_is_dark_and_invalid_values_fall_back_to_dark(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d:
            env = self._env(d)
            self.assertEqual(theme.load_choice(Path(d), env), "dark")
            path = theme.config_file(Path(d), env)
            path.parent.mkdir(parents=True)
            for raw in ('{"theme": "purple"}', '{"theme": 3}', "[1, 2]", "not json", ""):
                with self.subTest(raw=raw):
                    path.write_text(raw)
                    self.assertEqual(theme.load_choice(Path(d), env), "dark")
            self.assertEqual(theme.resolve("purple"), "dark")
            self.assertEqual(theme.resolve(None), "dark")
            with self.assertRaises(ValueError):
                theme.save_choice("purple", Path(d), env)

    def test_shared_file_read_is_capped_non_blocking_and_link_free(self):
        import time
        with tempfile.TemporaryDirectory(prefix="cl-") as d:
            env = self._env(d)
            path = theme.config_file(Path(d), env)
            path.parent.mkdir(parents=True)
            os.mkfifo(path)
            started = time.monotonic()
            self.assertEqual(theme.load_choice(Path(d), env), "dark", "a FIFO never blocks the launcher")
            self.assertLess(time.monotonic() - started, 1)
            path.unlink()
            real = Path(d) / "real.json"
            real.write_text('{"theme": "light"}')
            path.symlink_to(real)
            self.assertEqual(theme.load_choice(Path(d), env), "dark", "a symlink is not followed")
            path.unlink()
            path.write_text('{"theme": "light", "pad": "' + "x" * 5000 + '"}')
            self.assertEqual(theme.load_choice(Path(d), env), "dark", "oversized")

    def test_choice_persists_in_the_shared_file_and_keeps_other_keys(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d:
            env = self._env(d)
            path = theme.config_file(Path(d), env)
            self.assertEqual(path, Path(d) / "cfg" / "chaotic" / "theme.json")
            path.parent.mkdir(parents=True)
            path.write_text('{"other": 1}')
            for choice in ("light", "system", "dark", "LIGHT"):
                with self.subTest(choice=choice):
                    self.assertTrue(theme.save_choice(choice, Path(d), env))
                    self.assertEqual(theme.load_choice(Path(d), env), choice.lower())
            self.assertEqual(json.loads(path.read_text()), {"other": 1, "theme": "light"})
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["theme.json"], "no temp files left")

    def test_save_leaves_no_temp_on_failure_and_ignores_planted_symlinks(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d:
            env = self._env(d)
            path = theme.config_file(Path(d), env)
            path.parent.mkdir(parents=True)
            victim = Path(d) / "victim"
            victim.write_text("keep")
            for pid in (os.getpid(), os.getpid() + 1):          # the old fixed temp names
                os.symlink(victim, path.with_name(f"theme.json.{pid}.tmp"))
            self.assertTrue(theme.save_choice("light", Path(d), env))
            self.assertEqual(victim.read_text(), "keep")
            self.assertFalse(path.is_symlink())
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                self.assertFalse(theme.save_choice("dark", Path(d), env))
            names = sorted(p.name for p in path.parent.iterdir() if not p.is_symlink())
            self.assertEqual(names, ["theme.json"], "no temp files left")
            self.assertEqual(theme.load_choice(Path(d), env), "light")

    def test_set_theme_cli(self):
        with tempfile.TemporaryDirectory(prefix="cl-") as d, \
                mock.patch.dict(os.environ, self._env(d)), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            self.assertEqual(hub.main(["--set-theme", "light"]), 0)
            self.assertEqual(theme.load_choice(Path(d)), "light")
            self.assertEqual(hub.main(["--set-theme=system"]), 0)
            self.assertEqual(theme.load_choice(Path(d)), "system")
            self.assertEqual(hub.main(["--set-theme", "bogus"]), 2)
            self.assertEqual(theme.load_choice(Path(d)), "system")

    def test_cycle_and_one_off_override(self):
        self.assertEqual([theme.next_choice(c) for c in ("dark", "light", "system", "x")],
                         ["light", "system", "dark", "light"])
        self.assertEqual(hub.theme_override(["--theme=light"], {}), "light")
        self.assertEqual(hub.theme_override(["--windowed", "--theme", "system"], {}), "system")
        self.assertEqual(hub.theme_override([], {"CHAOTIC_THEME": "Light"}), "light")
        self.assertIsNone(hub.theme_override(["--theme=neon"], {}))
        self.assertIsNone(hub.theme_override([], {}))

    def test_gaming_mode_is_always_dark(self):
        for env in ({"XDG_CURRENT_DESKTOP": "gamescope"}, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}):
            with self.subTest(env=env):
                self.assertTrue(theme.gaming_mode(env))
                self.assertEqual(theme.resolve("light", gaming=theme.gaming_mode(env)), "dark")
                self.assertEqual(theme.resolve("system", gaming=True, system=lambda: "light"), "dark")
        self.assertFalse(theme.gaming_mode({"XDG_CURRENT_DESKTOP": "KDE", "SteamAppId": "0"}))
        # Steam runs on the desktop too (a KDE service), so its ids alone are not Gaming Mode
        self.assertFalse(theme.gaming_mode({"XDG_CURRENT_DESKTOP": "KDE", "SteamAppId": "2457830240",
                                            "SteamGameId": "2190000000", "SteamGamepadUI": "1"}))
        self.assertEqual(theme.resolve("light", gaming=False), "light")

    def test_look_change_in_gaming_mode_is_not_saved(self):
        """T in a forced-dark Gaming Mode window must not rewrite the shared desktop setting."""
        def fake_view(d, gaming):
            view = mock.Mock(gaming=gaming, home=Path(d), theme_choice="dark")
            view.flash = mock.Mock()
            return view
        with tempfile.TemporaryDirectory(prefix="cl-") as d, \
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(d) / "cfg")}):
            shared = Path(d) / "cfg" / "chaotic" / "theme.json"
            view = fake_view(d, gaming=True)
            hub.HubView.set_theme(view, "light")
            self.assertFalse(shared.exists())
            self.assertEqual(view.look, "dark")
            self.assertIn("not saved", view.flash.call_args[0][0])
            view = fake_view(d, gaming=False)
            hub.HubView.set_theme(view, "light")
            self.assertEqual(json.loads(shared.read_text())["theme"], "light")
            self.assertEqual(view.look, "light")

    def test_system_follows_portal_then_kde_else_dark(self):
        def runner(out="", exc=None):
            def run(*_a, **_k):
                if exc:
                    raise exc
                return mock.Mock(stdout=out)
            return run
        self.assertEqual(theme.portal_scheme(runner("(<uint32 1>,)\n")), "dark")
        self.assertEqual(theme.portal_scheme(runner("(<<uint32 2>>,)\n")), "light")
        self.assertIsNone(theme.portal_scheme(runner("(<uint32 0>,)")))
        self.assertIsNone(theme.portal_scheme(runner(exc=FileNotFoundError())))
        self.assertIsNone(theme.portal_scheme(runner(exc=__import__("subprocess").TimeoutExpired("gdbus", 1))))
        self.assertEqual(theme.kde_scheme("[General]\nColorScheme=BreezeDark\n"), "dark")
        self.assertEqual(theme.kde_scheme("[Colors:Window]\nBackgroundNormal=239,240,241\n"), "light")
        self.assertEqual(theme.kde_scheme("[Colors:Window]\nBackgroundNormal=32,35,38\n"), "dark")
        self.assertIsNone(theme.kde_scheme("[General]\nColorSchemeHash=abc\n"))
        with tempfile.TemporaryDirectory(prefix="cl-") as d:
            env = self._env(d)
            no_portal = runner(exc=OSError())
            self.assertEqual(theme.system_scheme(Path(d), env, no_portal), "dark", "nothing known: dark")
            (Path(d) / "cfg").mkdir()
            (Path(d) / "cfg" / "kdeglobals").write_text("[Colors:Window]\nBackgroundNormal=252,252,252\n")
            self.assertEqual(theme.system_scheme(Path(d), env, no_portal), "light")
            self.assertEqual(theme.system_scheme(Path(d), env, runner("(<uint32 1>,)")), "dark", "portal first")
        self.assertEqual(theme.resolve("system", system=lambda: "light"), "light")
        self.assertEqual(theme.resolve("system", system=lambda: 1 / 0), "dark")

    def test_palettes_meet_wcag_aa(self):
        self.assertEqual(set(theme.PALETTES), {"dark", "light"})
        keys = set(theme.PALETTES["dark"])
        for name, p in theme.PALETTES.items():
            with self.subTest(look=name):
                self.assertEqual(set(p), keys, "both looks define every colour")
                for fg, bg, need in (("text", "bg", 4.5), ("text", "tile", 4.5), ("muted", "bg", 4.5),
                                     ("muted", "tile", 4.5), ("faint", "bg", 4.5),     # GPL 7(b) credit
                                     ("focus", "tile", 4.5),                         # "Open" hint text
                                     ("focus", "bg", 4.5),                           # flash message + ring
                                     ):
                    self.assertGreaterEqual(theme.contrast(p[fg], p[bg]), need, f"{fg} on {bg}")
                for level, colour in p["level"].items():
                    self.assertGreaterEqual(theme.contrast(colour, p["tile"]), 3.0, f"status dot {level}")
                self.assertGreaterEqual(theme.contrast(p["focus"], p["tile_edge"]), 2.0,
                                        "focused outline stands out from unfocused ones")
                self.assertGreaterEqual(theme.contrast(p["focus"], p["text"]), 2.0, "focus is not just text colour")
        self.assertLess(theme.luminance(theme.PALETTES["dark"]["bg"]), 0.02)
        self.assertNotEqual(theme.PALETTES["dark"]["bg"], "#000000", "near-black, not pure black")
        self.assertGreater(theme.luminance(theme.PALETTES["light"]["bg"]), 0.8)
        self.assertEqual(theme.PALETTES["dark"]["focus"], "#f97316", "brand orange kept in dark")

    def test_hub_has_no_hardcoded_colours(self):
        source = (Path(hub.__file__)).read_text()
        import re
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{6}\b", source), [], "colours live in theme.PALETTES")

    def test_panel_content_is_never_themed(self):
        """Each tile's screen colour is the panel's, the same in either look."""
        before = {t.id: t.screen_bg for t in faceplates.builtins()}
        self.assertEqual(before, {"eink": "#f2f0e8", "pixel": "#06060a", "photos": "#0f0f16"})
        source = (Path(hub.__file__)).read_text()
        self.assertIn("fill=tile.screen_bg", source)
        self.assertNotIn("screen_bg =", source)
        self.assertEqual(theme.ink_on(placeholder.PAPER), "#52525b")
        self.assertEqual(theme.ink_on("#06060a"), "#a1a1aa")


class VdfTests(unittest.TestCase):
    def setUp(self):
        self.layout = ss.Layout(Path("/home/tester"))

    def test_appid_formula(self):
        exe = '"/home/tester/.local/bin/chaotic-launcher"'
        self.assertEqual(self.layout.appid, (zlib.crc32((exe + "Chaotic").encode()) & 0xFFFFFFFF) | 0x80000000)

    def test_install_appends_and_uninstall_restores_bytes(self):
        original = _vdf_with([OTHER])
        new, info = ss.plan(original, self.layout, install=True)
        self.assertTrue(info["changed"])
        entries = ss._shortcuts(ss.parse(new))
        self.assertEqual([k for _t, k, _v in entries], ["0", "1"])
        ours = entries[1][2]
        self.assertEqual(ss._get(ours, "AppName"), "Chaotic Screen Manager")
        self.assertEqual(ss._get(ours, "appid") & 0xFFFFFFFF, self.layout.appid)
        self.assertLess(ss._get(ours, "appid"), 0)                      # stored signed
        again, info2 = ss.plan(new, self.layout, install=True)
        self.assertFalse(info2["changed"])
        self.assertEqual(again, new)
        back, _ = ss.plan(new, self.layout, install=False)
        self.assertEqual(back, original)

    def test_install_renames_an_old_chaotic_entry_and_keeps_its_appid(self):
        old = [(t, k, "Chaotic" if k == "AppName" else v) for t, k, v in self.layout.entry()]
        raw = _vdf_with([OTHER, old])
        new, info = ss.plan(raw, self.layout, install=True)
        self.assertTrue(info["changed"])
        self.assertTrue(info["already_present"])
        entries = ss._shortcuts(ss.parse(new))
        self.assertEqual(len(entries), 2, "renamed in place, not duplicated")
        ours = entries[1][2]
        self.assertEqual(ss._get(ours, "AppName"), "Chaotic Screen Manager")
        self.assertEqual(ss._get(ours, "appid") & 0xFFFFFFFF, self.layout.appid, "same id: art + exclusion stay")
        self.assertEqual(entries[0][2], OTHER)
        self.assertEqual(ss.plan(new, self.layout, install=True)[1]["changed"], False)

    def test_dedicated_server_service_is_not_a_running_game(self):
        from unittest import mock
        lines = {"SteamLaunch AppId=": "", "steamapps/common/": (
            "11 /lib/steamapps/common/oot/server/coop_server --port 1\n"
            "12 /lib/steamapps/common/Hookshot/hookshot.AppImage\n")}
        cgroups = {"11": "0::/user.slice/app.slice/oot-coop-localserver.service\n",
                   "12": "0::/user.slice/app.slice/app-hookshot-1234.scope\n"}
        run = lambda argv, timeout=30: mock.Mock(stdout=lines[argv[-1]])
        real_read = Path.read_text
        def read(path, *a, **k):
            if str(path).startswith("/proc/"):
                return cgroups[str(path).split("/")[2]]
            return real_read(path, *a, **k)
        with mock.patch.object(ss, "_run", run), mock.patch.object(Path, "read_text", read):
            self.assertEqual(ss.running_games(0), ["Hookshot"], "the server keeps running; the game blocks")

    def test_uninstall_renumbers(self):
        raw = _vdf_with([self.layout.entry(), OTHER])
        new, _ = ss.plan(raw, self.layout, install=False)
        self.assertEqual([k for _t, k, _v in ss._shortcuts(ss.parse(new))], ["0"])

    def test_missing_file_starts_empty(self):
        new, info = ss.plan(None, self.layout, install=True)
        self.assertTrue(info["changed"])
        self.assertEqual(len(ss._shortcuts(ss.parse(new))), 1)

    def test_refuses_non_roundtrip(self):
        bad = _vdf_with([OTHER]) + b"\x08"
        with self.assertRaises(ss.ShortcutError):
            ss.plan(bad, self.layout, install=True)

    def test_uint64_values_roundtrip(self):
        raw = ss.serialize([(0x00, "shortcuts", [(0x00, "0", [(0x07, "big", 2 ** 63 + 5)])])])
        self.assertEqual(ss.serialize(ss.parse(raw)), raw)
        self.assertEqual(struct.unpack("<Q", raw[-11:-3])[0], 2 ** 63 + 5)


class SteamRestartTests(unittest.TestCase):
    """start_steam waits for the unit to finish stopping and confirms Steam is back (no real systemctl)."""

    def _fake(self, states, running):
        calls = []

        def run(argv, timeout=30):
            calls.append(argv[2] if argv[:2] == ["systemctl", "--user"] else argv[0])
            out = states.pop(0) if argv[2:3] == ["is-active"] and states else "active"
            return mock.Mock(returncode=0, stdout=out + "\n", stderr="")
        return calls, mock.patch.multiple(ss, _run=run, steam_running=lambda: running.pop(0) if running else True,
                                          time=mock.Mock(monotonic=mock.Mock(side_effect=range(10 ** 6)),
                                                         sleep=lambda s: None))

    def test_waits_for_deactivating_unit_before_start(self):
        calls, patch = self._fake(["deactivating", "deactivating", "inactive", "inactive", "active"], [True])
        with patch:
            self.assertEqual(ss.start_steam("unit"), "started unit")
        self.assertLess(calls.index("start"), len(calls))
        self.assertEqual(calls[:3], ["is-active", "is-active", "is-active"])

    def test_reports_loudly_when_steam_never_returns(self):
        calls, patch = self._fake(["inactive"] * 400, [False] * 400)
        with patch:
            out = ss.start_steam("unit", verify_sec=3)
        self.assertTrue(out.startswith("STEAM NOT RUNNING"))
        self.assertEqual(calls.count("start"), 2)


class ScratchApplyTests(unittest.TestCase):
    """Full install/uninstall against a scratch Steam root: Steam is never contacted."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cl-")
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.root = Path(self.tmp.name) / "steam"
        cfg = self.root / "userdata/42/config"
        cfg.mkdir(parents=True)
        self.vdf = cfg / "shortcuts.vdf"
        self.original = _vdf_with([OTHER])
        self.vdf.write_bytes(self.original)

    def _no_steam(self):
        def boom(*a, **k):
            raise AssertionError(f"touched Steam: {a}")
        return mock.patch.multiple(ss, stop_steam=boom, start_steam=boom, steam_running=boom,
                                   gaming_mode_active=boom, running_games=boom)

    def test_dry_run_writes_nothing(self):
        with self._no_steam():
            out = ss.apply(install=True, dry_run=True, steam_root=self.root, home=self.home)
        self.assertFalse(out["written"])
        self.assertEqual(self.vdf.read_bytes(), self.original)
        self.assertEqual(out["would"][0], "write shortcuts.vdf")

    def test_install_then_uninstall(self):
        with self._no_steam():
            out = ss.apply(install=True, dry_run=False, steam_root=self.root, home=self.home)
            self.assertTrue(out["files"][0]["written"])
            self.assertTrue(Path(out["files"][0]["backup"]).exists())
            self.assertTrue(ss.status(self.root, self.home)["users"][0]["installed"])
            if shutil.which("rsvg-convert"):
                self.assertEqual(len(out["files"][0]["art_written"]), 5)
            ss.apply(install=False, dry_run=False, steam_root=self.root, home=self.home)
        self.assertEqual(self.vdf.read_bytes(), self.original)
        st = ss.status(self.root, self.home)["users"][0]
        self.assertEqual((st["installed"], st["grid_art"]), (False, []))
        for b in self.vdf.parent.glob("shortcuts.vdf.chaotic-launcher-bak-*"):
            b.unlink()

    def test_fake_home_refuses_real_root(self):
        with self._no_steam(), self.assertRaises(ss.ShortcutError):
            ss.apply(install=True, dry_run=True, steam_root=None, home=self.home)


if __name__ == "__main__":
    unittest.main()
