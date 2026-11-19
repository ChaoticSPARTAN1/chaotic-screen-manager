# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Chaotic menu model + input gating, Steam shortcut VDF tool, install.sh, unit files."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from chaotic_eink import menu, paths
from chaotic_eink.tools import add_steam_shortcut as shortcut

from ._support import PYTHON, REPO, ScratchHome, env, install_scratch, needs_site


class FakeClient:
    def __init__(self):
        self.calls = []
        self.jobs = []
        self.settings = {"device_address": "00:00:00:00:00:00", "game_time_display_mode": "auto",
                         "display_time_format": "12", "weather_temperature_unit": "celsius", "display_auto_dst": True,
                         "weather_recent_locations": [{"name": "Recent City"}], "photo_frame_interval_minutes": 5,
                         "timeline_sec": 300, "auto_refresh": True}

    def health(self, timeout=3):
        return {"owner": "chaotic", "connected": True, "dry_run": True, "health": {"attention": []}}

    def rpc(self, method, *args, timeout=None, **kwargs):
        self.calls.append((method, args))
        answers = {
            "get_settings": self.settings, "get_status": {"connection_state": "on", "battery": 80},
            "chaotic_list_screens": [{"id": "note", "title": "Note"}],
            "chaotic_album_list": [{"name": "Trip", "folder": "Trip", "visible": 3}],
            "chaotic_album_get": {"name": "Trip", "settings": {"interval_sec": 300, "order": "sequence", "caption": "none"},
                                  "photos": []},
            "chaotic_get_rotation": {"enabled": False, "minutes": 5, "items": ["module:0", "module:4"]},
            "list_photo_frame_files": [{"name": "a.png", "path": "/p/a.png"}],
            "list_custom_assets": [{"name": "c.png", "path": "/c/c.png"}],
            "get_display_options": {"zones": [{"id": "America/New_York"}, {"id": "Europe/Berlin"}, {"id": "UTC"}]},
            "get_ip_location": {"city": "Detected"},
            "chaotic_get_config": {"game_policy": {"mode": "off"}, "refresh": {"mode": "scheduled", "live_interval_sec": 60,
                                                                                 "in_game_interval_sec": 60},
                                   "agent": {"badge": True}},
        }
        if method == "get_weather_location_options":
            if args:
                offset = args[2]
                return {"items": [{"label": f"City {offset}"}], "next_offset": 40 if offset == 0 else None}
            return {"countries": [{"code": "US", "label": "United States"}]}
        return answers.get(method, True)

    def run_job(self, method, args, kwargs, wait_sec=180):
        self.jobs.append((method, list(args)))
        return {"state": "done", "result": [{"name": "JSAUX E-INK", "address": "00:00:00:00:00:00", "width": 648}]
                if method == "scan" else True}


def rows(model):
    return [r.label for r in model.page.rows]


def select(model, label_prefix):
    for index, row in enumerate(model.page.rows):
        if row.label.strip().startswith(label_prefix):
            model.page.cursor = index
            model.activate()
            return
    raise AssertionError(f"no row {label_prefix!r} in {rows(model)}")


class MenuModel(unittest.TestCase):
    def setUp(self):
        self._env = env(CHAOTIC_EINK_UPSTREAM_DIR=str(REPO / "upstream"))
        self._env.__enter__()
        self.addCleanup(self._env.__exit__, None, None, None)
        self.client = FakeClient()
        self.home = Path(tempfile.mkdtemp())
        self.model = menu.MenuModel(self.client, runner=lambda fn: fn(), labels=menu.Labels("en"), home=self.home)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def test_home_lists_every_page(self):
        labels = rows(self.model)
        for page in ("Screens", "Photo albums", "Connection", "Game Time mode", "Rotation", "Photo frame", "Custom images",
                     "Display options", "Settings", "In-game options", "Open full settings"):
            self.assertIn(page, labels)

    def test_screens_and_chaotic_screens(self):
        select(self.model, "Screens")
        select(self.model, "Clock")
        self.assertEqual(self.client.jobs[-1], ("send_clock", []))
        select(self.model, "Chaotic: Note")
        self.assertEqual(self.client.jobs[-1], ("chaotic_show_screen", ["note", {}]))

    def test_photo_albums_page(self):
        select(self.model, "Photo albums")
        select(self.model, "Trip")
        self.assertEqual(self.model.page.title, "Trip")
        select(self.model, "Show on the E-Ink")
        self.assertEqual(self.client.jobs[-1], ("chaotic_album_show", ["Trip"]))
        select(self.model, "Show on the Pixel")
        self.assertEqual(self.client.jobs[-1], ("chaotic_album_show_pixel", ["Trip"]))
        select(self.model, "Next photo every")
        self.assertEqual(self.client.jobs[-1], ("chaotic_album_settings", ["Trip", {"interval_sec": 600}]))
        select(self.model, "Order")
        self.assertEqual(self.client.jobs[-1], ("chaotic_album_settings", ["Trip", {"order": "shuffle"}]))

    def test_connection_scan_pick_connect(self):
        select(self.model, "Connection")
        select(self.model, "Power Off")
        self.assertEqual(self.client.jobs[-1], ("set_connection_enabled", [False]))
        select(self.model, "Scan for panels")
        self.assertEqual(self.model.page.title, "Pick a panel")
        self.assertIn("verified 648x480", rows(self.model)[0])
        select(self.model, "JSAUX E-INK")
        self.assertEqual(self.client.jobs[-1], ("connect", ["00:00:00:00:00:00"]))

    def test_settings_timezone_dst_and_weather_country_city_more(self):
        select(self.model, "Settings")
        select(self.model, "Timezone")
        select(self.model, "America")
        select(self.model, "New_York")
        self.assertEqual(self.client.jobs[-1], ("save_settings", [{"display_timezone": "America/New_York"}]))
        self.model.back(); self.model.back()
        select(self.model, "Auto DST")
        self.assertEqual(self.client.jobs[-1], ("save_settings", [{"display_auto_dst": False}]))
        select(self.model, "Weather location")
        self.assertIn("Auto (detected: Detected)", rows(self.model))
        self.assertIn("Recent: Recent City", rows(self.model))
        select(self.model, "United States")
        self.assertEqual(rows(self.model), ["City 0", "More…"])
        select(self.model, "More…")
        select(self.model, "City 40")
        method, args = self.client.jobs[-1]
        self.assertEqual(args[0]["weather_location_mode"], "manual")

    def test_custom_delete_needs_confirmation(self):
        select(self.model, "Custom images")
        select(self.model, "delete c.png")
        self.assertNotIn(("delete_custom_asset", ["/c/c.png"]), self.client.jobs)
        select(self.model, "CONFIRM delete c.png")
        self.assertIn(("delete_custom_asset", ["/c/c.png"]), self.client.jobs)

    def test_file_browser(self):
        pictures = self.home / "Pictures"
        (pictures / "sub").mkdir(parents=True)
        (pictures / "photo.JPG").write_bytes(b"x")
        (pictures / "notes.txt").write_text("x")
        (pictures / ".hidden.png").write_bytes(b"x")
        select(self.model, "Photo frame")
        select(self.model, "Add photos")
        labels = rows(self.model)
        self.assertIn("photo.JPG", labels)
        self.assertIn("sub/", labels)
        self.assertNotIn("notes.txt", labels)
        self.assertNotIn(".hidden.png", labels)
        select(self.model, "Use this folder")
        self.assertEqual(self.client.jobs[-1], ("set_photo_frame_folder", [str(pictures)]))
        select(self.model, "photo.JPG")
        self.assertEqual(self.client.jobs[-1], ("import_photo_frame_asset", [str(pictures / "photo.JPG")]))

    def test_in_game_options_refresh_rate(self):
        select(self.model, "In-game options")
        select(self.model, "Refresh mode")
        self.assertEqual(self.client.jobs[-1], ("chaotic_set_refresh", ["fast"]))
        select(self.model, "Refresh every 5 min")
        self.assertEqual(self.client.jobs[-1], ("chaotic_set_refresh", ["", 300, 0]))
        select(self.model, "Refresh every 1 h")
        self.assertEqual(self.client.jobs[-1], ("chaotic_set_refresh", ["", 3600, 0]))
        select(self.model, "Fast mode minimum gap")
        self.assertEqual(self.client.jobs[-1], ("chaotic_set_refresh", ["", 0, 0, 5]))

    def test_back_from_home_closes(self):
        self.assertFalse(self.model.handle("back"))


class Gating(unittest.TestCase):
    def setUp(self):
        self._env = env(CHAOTIC_EINK_UPSTREAM_DIR=str(REPO / "upstream"))
        self._env.__enter__()
        self.addCleanup(self._env.__exit__, None, None, None)

    def gate(self):
        return menu.upstream_import("desktop_controller").InputGate()

    def test_rules(self):
        gate = self.gate()
        self.assertFalse(menu.accept_raw_action("down", 1000, 1010, focused=False, grabbed=False, viewable=True, gate=gate))
        self.assertFalse(menu.accept_raw_action("down", 1000, 1300, focused=True, grabbed=False, viewable=True, gate=gate))
        self.assertFalse(menu.accept_raw_action("down", 1000, 1010, focused=True, grabbed=True, viewable=True, gate=gate))
        self.assertTrue(menu.accept_raw_action("down", 2000, 2010, focused=True, grabbed=False, viewable=True, gate=gate))
        self.assertFalse(menu.accept_raw_action("down", 2050, 2060, focused=True, grabbed=False, viewable=True, gate=gate),
                         "duplicate within 80 ms")

    def test_drain(self):
        import queue
        q = queue.Queue()
        for i in range(3):
            q.put(("down", i))
        self.assertEqual(menu.drain(q), 3)
        self.assertTrue(q.empty())

    def test_language_falls_back_to_steam_registry(self):
        home = Path(tempfile.mkdtemp())
        try:
            (home / ".steam").mkdir()
            (home / ".steam/registry.vdf").write_text('"Registry"\n{\n "HKCU"\n {\n  "Software"\n  {\n   "Valve"\n   {\n'
                                                      '    "Steam"\n    {\n     "language"\t\t"german"\n    }\n   }\n  }\n }\n}\n')
            labels = menu.Labels("", home=home)
            self.assertEqual(labels.language, "de")
            self.assertNotEqual(labels.get("module_clock", "Clock"), "")
            self.assertEqual(menu.Labels("fr", home=home).language, "fr")
        finally:
            shutil.rmtree(home)

    def test_upstream_reader_contract(self):
        controller = menu.upstream_import("desktop_controller")
        for name in ("RawGamepadInput", "RawPuckInput", "InputGate"):
            self.assertTrue(hasattr(controller, name))
        self.assertEqual(set(controller.RAW_KEY_ACTIONS.values()), {"up", "down", "left", "right", "activate", "back"})


class SteamShortcut(unittest.TestCase):
    def test_roundtrip_install_uninstall_on_a_scratch_vdf(self):
        with ScratchHome():
            tmp = Path(tempfile.mkdtemp())
            try:
                vdf = tmp / "shortcuts.vdf"
                other = [(0x02, "appid", -123), (0x01, "AppName", "Other"), (0x01, "Exe", '"/x"'), (0x00, "tags", [])]
                vdf.write_bytes(shortcut.serialize([(0x00, "shortcuts", [(0x00, "0", other)])]))
                original = vdf.read_bytes()
                dry = shortcut.apply(install=True, vdf=vdf, dry_run=True)
                self.assertTrue(dry["roundtrip_identical"])
                self.assertFalse(dry["written"])
                self.assertEqual(vdf.read_bytes(), original)
                result = shortcut.apply(install=True, vdf=vdf, dry_run=False)
                self.assertTrue(result["written"])
                self.assertTrue(Path(result["backup"]).exists())
                status = shortcut.status(vdf)
                self.assertTrue(status["installed"])
                self.assertEqual(status["launch_options"], "--menu")
                self.assertEqual(status["appid"] & 0x80000000, 0x80000000)
                from chaotic_eink import config as config_mod
                self.assertIn(str(status["appid"]), config_mod.load()["game_exclude_appids"])
                again = shortcut.apply(install=True, vdf=vdf, dry_run=False)
                self.assertFalse(again["changed"], "idempotent")
                if shutil.which("rsvg-convert"):
                    self.assertEqual(len(result["grid_art"]), 5)
                    import struct as _struct
                    for name, (w, h, _f, _o) in zip(shortcut.grid_art_names(status["appid"]), shortcut.GRID_ART.values()):
                        head = (tmp / "grid" / name).read_bytes()[:24]
                        self.assertEqual(_struct.unpack(">II", head[16:24]), (w, h), f"{name} at its true size")
                removed = shortcut.apply(install=False, vdf=vdf, dry_run=False)
                self.assertEqual(vdf.read_bytes(), original)
                self.assertEqual(sorted(removed["grid_art_removed"]), sorted(result.get("grid_art", [])))
                self.assertFalse(list((tmp / "grid").glob(f"{status['appid']}*.png")) if (tmp / "grid").exists() else [])
                self.assertNotIn(str(status["appid"]), config_mod.load()["game_exclude_appids"])
            finally:
                shutil.rmtree(tmp)

    def test_scratch_process_never_touches_real_steam(self):
        """Rule: a scratch-prefix process must not find the real shortcuts.vdf
        nor run `steam -shutdown` / start Steam (every Steam-touching call is trapped)."""
        from unittest import mock
        with ScratchHome() as home, env(CHAOTIC_EINK_ALLOW_REAL_SYSTEMD=None):
            self.assertEqual(shortcut.steam_home(), paths.home_override())
            self.assertFalse(shortcut.may_touch_real_steam())
            vdf = home.path(".local/share/Steam/userdata/1/config/shortcuts.vdf")
            vdf.parent.mkdir(parents=True)
            vdf.write_bytes(shortcut.serialize([(0x00, "shortcuts", [])]))
            self.assertEqual(shortcut.find_vdf(), vdf, "the scratch home's vdf, never ~/.local/share/Steam")

            def trap(*_a, **_k):
                raise AssertionError("touched real Steam from a scratch process")
            with mock.patch.object(shortcut, "stop_steam", trap), mock.patch.object(shortcut, "restart_steam",
                                                                                    lambda how: how == "none" or trap()), \
                    mock.patch.object(shortcut, "steam_running", trap), \
                    mock.patch.object(shortcut, "gaming_mode_active", trap), \
                    mock.patch.object(shortcut, "write_grid_art", lambda v, a: []):
                result = shortcut.apply(install=True, vdf=None, dry_run=False)
                self.assertEqual(result["steam_restart"], "none")
                shortcut.apply(install=False, vdf=None, dry_run=False)

    def test_real_run_refuses_in_gaming_mode_and_restarts_steam_only_if_it_ran(self):
        from unittest import mock
        # every Steam/systemd touch is mocked below, so lift the scratch guard for this test
        with ScratchHome(), env(CHAOTIC_EINK_ALLOW_REAL_SYSTEMD="1"):
            tmp = Path(tempfile.mkdtemp())
            try:
                vdf = tmp / "shortcuts.vdf"
                vdf.write_bytes(shortcut.serialize([(0x00, "shortcuts", [])]))
                calls = []
                with mock.patch.object(shortcut, "find_vdf", lambda: vdf), \
                        mock.patch.object(shortcut, "stop_steam", lambda: calls.append("stop")), \
                        mock.patch.object(shortcut, "restart_steam", lambda how: calls.append(f"restart:{how}")), \
                        mock.patch.object(shortcut, "write_grid_art", lambda v, a: []):
                    with mock.patch.object(shortcut, "gaming_mode_active", lambda: True):
                        with self.assertRaises(RuntimeError):
                            shortcut.apply(install=True, vdf=None, dry_run=False)
                    self.assertEqual(calls, [], "nothing stopped in Gaming Mode")
                    with mock.patch.object(shortcut, "gaming_mode_active", lambda: False), \
                            mock.patch.object(shortcut, "steam_running", lambda: False):
                        self.assertEqual(shortcut.apply(install=True, vdf=None, dry_run=False)["steam_restart"], "none")
                    self.assertEqual(calls, ["restart:none"], "Steam was not running: not stopped, not started")
                    calls.clear()
                    with mock.patch.object(shortcut, "gaming_mode_active", lambda: False), \
                            mock.patch.object(shortcut, "steam_running", lambda: True), \
                            mock.patch.object(shortcut, "_user_unit_active", lambda unit: unit == shortcut.STEAM_UNIT):
                        shortcut.apply(install=False, vdf=None, dry_run=False)
                    self.assertEqual(calls, ["stop", "restart:unit"])
            finally:
                shutil.rmtree(tmp)

    def test_game_filter_accepts_every_appid_form(self):
        from chaotic_eink.game import appid_forms
        appid = shortcut.shortcut_appid('"/x"', "Chaotic E-Ink")
        forms = appid_forms(appid)
        self.assertIn(str(appid - (1 << 32)), forms)
        self.assertIn(str((appid << 32) | 0x02000000), forms)
        self.assertEqual(appid_forms((appid << 32) | 0x02000000), forms)


class GameFilter(unittest.TestCase):
    def test_helpers_and_shortcut_are_never_the_running_game(self):
        from chaotic_eink import game

        class Main:
            @staticmethod
            def _process_session_minutes(pid):
                return 7

            @staticmethod
            def _steam_app_id_for_game_dir(game_dir, root):
                return "620" if game_dir == "Portal 2" else ""

            @staticmethod
            def _parse_gameprocess_log(text):
                return None

        outputs = {
            "SteamLaunch AppId=": "100 reaper SteamLaunch AppId=3000000000 -- /home/deck/.local/bin/chaotic-eink-app --menu\n"
                                  "200 reaper SteamLaunch AppId=620 -- /games/steamapps/common/Portal 2/portal2\n",
            "steamapps/common/": "",
        }
        found = game.find_running_game(Main, runner=lambda argv, env: outputs[argv[-1]], excluded=set(),
                                       steam_root=Path("/nonexistent"))
        self.assertEqual(found["app_id"], "620")
        outputs["SteamLaunch AppId="] = outputs["SteamLaunch AppId="].splitlines()[0] + "\n"
        self.assertIsNone(game.find_running_game(Main, runner=lambda argv, env: outputs[argv[-1]], excluded=set(),
                                                 steam_root=Path("/nonexistent")))
        outputs["SteamLaunch AppId="] = "300 reaper SteamLaunch AppId=777 -- /x/steamapps/common/Thing/t\n"
        self.assertIsNone(game.find_running_game(Main, runner=lambda argv, env: outputs[argv[-1]],
                                                 excluded=game.appid_forms(777), steam_root=Path("/nonexistent")))

    def test_refresh_rate_fallback_stages(self):
        from chaotic_eink import game

        class Main:
            @staticmethod
            def _parse_active_refresh_rate(text):
                import re
                match = re.search(r"([0-9]+(?:\.[0-9]+)?)\*", text)
                return int(float(match.group(1)) + 0.5) if match else None

        calls = []

        def runner(argv, env):
            calls.append((argv[0], (env or {}).get("DISPLAY")))
            if argv[:2] == ["systemctl", "--user"]:
                return state["session"]
            if argv[0] == "xrandr":
                return state["xrandr"]
            if argv[0] == "xprop":
                return "GAMESCOPE_FOCUSED_APP(CARDINAL) = 0\nGAMESCOPE_REFRESH_RATE(CARDINAL) = 90000\n"
            return ""

        state = {"session": "inactive\n", "xrandr": ""}
        clock = {"t": 0.0}
        probe = game.RefreshRateProbe(lambda: None, runner=runner, clock=lambda: clock["t"])
        self.assertIsNone(probe.read(Main))
        self.assertEqual(probe.source, "none")
        self.assertFalse(any(c[0] == "xrandr" for c in calls), "stage 2 skipped while gamescope-session is inactive")
        state.update(session="active\n", xrandr="eDP 800x1280 90.00*+\n")
        clock["t"] += 31
        self.assertEqual(probe.read(Main), 90)
        self.assertEqual(probe.source, "xrandr:1")
        state["xrandr"] = ""
        clock["t"] += 31
        self.assertEqual(probe.read(Main), 90)
        self.assertEqual(probe.source, "xprop")
        upstream = game.RefreshRateProbe(lambda: 60, runner=runner, clock=lambda: clock["t"] + 100)
        self.assertEqual(upstream.read(Main), 60)
        self.assertEqual(upstream.source, "upstream")


class Install(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        prefix = Path(tempfile.mkdtemp())
        try:
            proc = subprocess.run([str(REPO / "install.sh"), "--prefix", str(prefix / "x"), "--dry-run"],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("NOT done by install", proc.stdout)
            self.assertFalse((prefix / "x").exists())
        finally:
            shutil.rmtree(prefix)

    def test_install_writes_only_its_own_files_and_units_verify(self):
        prefix = Path(tempfile.mkdtemp())
        try:
            install_scratch(prefix, units=True)
            self.assertFalse((prefix / "config/OWNER_CHAOTIC").exists(), "no ownership flag")
            self.assertFalse(list((prefix / "systemd").glob("jsaux-eink-daemon.service.d")), "no stock drop-in")
            self.assertTrue((prefix / "share/app/pristine.zip").exists())
            self.assertFalse((prefix / "share/app/upstream/py_modules").exists())
            unit = (prefix / "systemd/chaotic-eink-daemon.service").read_text()
            self.assertIn(f"ConditionPathExists={prefix}/config/OWNER_CHAOTIC", unit)
            self.assertIn("-m chaotic_eink.launcher daemon", unit)
            if shutil.which("systemd-analyze"):
                proc = subprocess.run(["systemd-analyze", "--user", "verify",
                                       str(prefix / "systemd/chaotic-eink-daemon.service"),
                                       str(prefix / "systemd/chaotic-eink-maint.service"),
                                       str(prefix / "systemd/chaotic-eink-maint.timer")],
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stderr)
            desktop = (prefix / "applications/chaotic-eink.desktop").read_text()
            self.assertIn("Name=Chaotic E-Ink", desktop)
            self.assertIn("--menu", desktop)
            if shutil.which("desktop-file-validate"):
                proc = subprocess.run(["desktop-file-validate", str(prefix / "applications/chaotic-eink.desktop")],
                                      capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        finally:
            shutil.rmtree(prefix)

    def test_uninstall_dry_run(self):
        home = tempfile.mkdtemp()
        try:
            proc = subprocess.run([str(REPO / "uninstall.sh"), "--dry-run"], capture_output=True, text=True,
                                  timeout=60, env={**os.environ, "CHAOTIC_EINK_HOME": home})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("would", proc.stdout)
        finally:
            shutil.rmtree(home, ignore_errors=True)


@needs_site
class DesktopSelfTest(unittest.TestCase):
    def test_full_app_self_test_against_a_dry_run_daemon(self):
        from ._support import DaemonHarness, daemon_prefix
        prefix = daemon_prefix("selftest")
        daemon = DaemonHarness(prefix).start()
        try:
            environment = daemon.environment()
            environment.pop("CHAOTIC_EINK_DRY_RUN", None)
            environment["CHAOTIC_EINK_DRY_RUN"] = "1"
            proc = subprocess.run([str(prefix / "bin/chaotic-eink-app"), "--self-test"], env=environment,
                                  capture_output=True, text=True, timeout=120, cwd="/")
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
            data = json.loads(proc.stdout)
            self.assertIn("status", json.dumps(data))
        finally:
            daemon.stop()
            shutil.rmtree(prefix, ignore_errors=True)
