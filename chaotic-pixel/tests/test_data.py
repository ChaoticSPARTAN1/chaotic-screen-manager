# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Providers on fixtures: Steam context, weather, Codex usage, FPS inputs, perf, power, time."""

from __future__ import annotations

import datetime as dt
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests import _util
from chaotic_pixel.core.power import parse_line
from chaotic_pixel.core.spawn import FakeRunner, Result
from chaotic_pixel.data import codex_quota as cq
from chaotic_pixel.data import fps, procscan, timeutil, vdf
from chaotic_pixel.data.base import ProviderEnv
from chaotic_pixel.data.perf import PerfProvider
from chaotic_pixel.data.registry import ProviderRegistry
from chaotic_pixel.data.steam import SteamLibrary, SteamProvider
from chaotic_pixel.data.weather import WeatherProvider, classify, next_three_days


# ---------------------------------------------------------------- fake /proc
class FakeProc:
    def __init__(self, root: Path):
        self.root = root
        (root / "self/ns").mkdir(parents=True)
        os.symlink("mnt:[4026531841]", root / "self/ns/mnt")

    def add(self, pid, comm, ppid, env, mnt="mnt:[4026531841]", start=None, cgroup=None, maps=None,
            environ_readable=True):
        d = self.root / str(pid)
        (d / "ns").mkdir(parents=True)
        (d / "comm").write_text(comm + "\n")
        if start is None:
            (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 0 0\n")
        else:   # full layout: starttime is field 22
            rest = " ".join(["0"] * 15)
            (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 {start} {rest}\n")
        if environ_readable:
            (d / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0")
        else:   # a directory: open() fails like an unreadable environ
            (d / "environ").mkdir()
        (d / "cmdline").write_bytes(comm.encode() + b"\0")
        if cgroup is not None:
            (d / "cgroup").write_text(cgroup)
        if maps is not None:
            (d / "maps").write_text(maps)
        os.symlink(mnt, d / "ns/mnt")


class SteamTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _util.mkdtemp(self)
        self.root = self.tmp / "Steam"
        sd = self.tmp / "SDCARD"
        (self.root / "steamapps").mkdir(parents=True)
        (sd / "steamapps").mkdir(parents=True)
        (self.root / "steamapps/libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n "0"\n {\n  "path" "%s"\n }\n "1"\n {\n  "path" "%s"\n }\n}\n' % (self.root, sd))
        (sd / "steamapps/appmanifest_1245620.acf").write_text('"AppState"\n{\n "appid" "1245620"\n "name" "ELDEN RING"\n}\n')
        cfg = self.root / "userdata/42/config"
        cfg.mkdir(parents=True)
        node = vdf.BinNode()
        sc = vdf.BinNode()
        e = vdf.BinNode()
        e.append((vdf.T_INT32, "appid", -1234567890))
        e.append((vdf.T_STR, "AppName", "Example Shortcut Game"))
        sc.append((vdf.T_MAP, "0", e))
        node.append((vdf.T_MAP, "shortcuts", sc))
        (cfg / "shortcuts.vdf").write_bytes(vdf.dumps_binary(node))
        self.shortcut_id = -1234567890 & 0xFFFFFFFF
        self.cfg = cfg
        self._write_playtime(600)
        self.proc = FakeProc(self.tmp / "proc")

    def _write_playtime(self, minutes):
        (self.cfg / "localconfig.vdf").write_text(
            '"UserLocalConfigStore"\n{\n "Software"\n {\n  "Valve"\n  {\n   "Steam"\n   {\n    "apps"\n    {\n'
            '     "1245620"\n     {\n      "Playtime" "%d"\n     }\n    }\n   }\n  }\n }\n}\n' % minutes)

    def test_title_from_second_library_and_shortcut(self):
        lib = SteamLibrary(self.root)
        self.assertEqual(lib.title_for("1245620"), ("ELDEN RING", "appmanifest"))
        gid = str((self.shortcut_id << 32) | 0x02000000)
        self.assertEqual(lib.title_for(gid), ("Example Shortcut Game", "shortcuts.vdf"))
        self.assertEqual(lib.title_for("999", "game.exe"), ("game.exe", "process"))

    def test_session_baseline_survives_localconfig_rewrite(self):
        self.proc.add(500, "eldenring.exe", 1, {"SteamAppId": "1245620", "SteamGameId": "1245620"})
        now = [1_000_000.0]
        prov = SteamProvider(proc=str(self.tmp / "proc"), steam_root=str(self.root))
        prov.env = ProviderEnv(paths=None, runner=None, settings=lambda: {}, now=lambda: now[0])
        v = prov.poll()
        self.assertEqual((v["title"], v["total_minutes"]), ("ELDEN RING", 600))
        self._write_playtime(605)    # Steam rewrites mid-session
        now[0] += 7 * 60
        v = prov.poll()
        self.assertEqual((v["session_minutes"], v["total_minutes"]), (7, 607))

    def test_launchers_are_ignored(self):
        self.proc.add(600, "steam", 1, {"SteamAppId": "1245620"})
        self.proc.add(601, "reaper", 600, {"SteamAppId": "1245620"})
        self.assertIsNone(procscan.pick_game(procscan.find_games(str(self.tmp / "proc"))))


class WeatherTests(unittest.TestCase):
    def test_forecast_is_next_three_city_local_days(self):
        daily = {"time": ["2026-11-14", "2026-11-15", "2026-11-16", "2026-11-17", "2026-11-18"],
                 "weather_code": [0, 2, 3, 0, 61], "temperature_2m_max": [10, 11, 12, 13, 14]}
        out = next_three_days(daily, "2026-11-14")
        self.assertEqual([d["date"] for d in out], ["2026-11-15", "2026-11-16", "2026-11-17"])
        self.assertEqual([d["kind"] for d in out], ["partly-cloudy", "cloudy", "clear"])

    def test_code_tables(self):
        self.assertEqual(classify(116, "wttr"), ("partly-cloudy", "Partly cloudy"))
        self.assertEqual(classify(95, "wmo")[0], "thunder")
        self.assertEqual(classify("x", "wmo"), ("unknown", "Unknown"))

    def test_local_flow_with_fixtures(self):
        calls = []

        def fake_get(url, params=None, headers=None, timeout=15):
            calls.append((url, params, headers))
            if "wttr.in" in url:
                return {"nearest_area": [{"areaName": [{"value": "Portland"}], "latitude": "45.5",
                                          "longitude": "-122.6"}],
                        "current_condition": [{"weatherCode": "116", "temp_C": "11", "humidity": "71",
                                               "windspeedKmph": "14"}]}
            # city-local "today" for a UTC-8 city at 2026-11-15 06:00 UTC is 2026-11-14
            return {"utc_offset_seconds": -28800, "daily": {"time": ["2026-11-14", "2026-11-15", "2026-11-16",
                                                                     "2026-11-17"], "weather_code": [1, 2, 3, 0]}}

        p = WeatherProvider()
        p.env = ProviderEnv(paths=None, runner=None, settings=lambda: {"weather_location": "Local"},
                            http_get_json=fake_get,
                            now=lambda: dt.datetime(2026, 11, 15, 6, tzinfo=dt.timezone.utc).timestamp())
        v = p.poll()
        self.assertEqual(v["location"], "Portland")
        self.assertEqual(v["current"]["word"], "Partly cloudy")
        self.assertEqual([d["date"] for d in v["forecast"]], ["2026-11-15", "2026-11-16", "2026-11-17"])
        for _url, params, headers in calls:
            self.assertTrue(headers["User-Agent"].startswith("chaotic-pixel/"))
            self.assertLessEqual(set((params or {})), {"format", "latitude", "longitude", "timezone", "daily",
                                                        "forecast_days"})


# ---------------------------------------------------------------- Codex usage
def _iso(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _token_line(t: float, total: int) -> str:
    return json.dumps({"timestamp": _iso(t), "type": "event_msg",
                       "payload": {"type": "token_count", "info": {"total_token_usage": {"total_tokens": total}}}})


def usage_reply(windows, extra=None, plan="plus"):
    """windows: list of (length_s, used_percent) for the main block, primary first."""
    block = {}
    for key, (length, used) in zip(("primary_window", "secondary_window"), windows):
        block[key] = {"used_percent": used, "limit_window_seconds": length, "reset_at": 4_000_000_000}
    d = {"plan_type": plan, "rate_limit": block}
    if extra:
        d["additional_rate_limits"] = extra
    return d


class CodexUsageTests(unittest.TestCase):
    TIDS = [f"019a0000-1111-2222-3333-44445555000{i}" for i in range(3)]

    def _home(self):
        home = _util.mkdtemp(self)
        day = home / "sessions" / time.strftime("%Y/%m/%d")
        day.mkdir(parents=True)
        (home / "thread-writer-locks").mkdir()
        now = time.time()
        # thread 0: active a minute ago, 2000 tokens in the last hour on top of 10000 from 2 days ago
        f0 = day / f"rollout-x-{self.TIDS[0]}.jsonl"
        f0.write_text("\n".join([_token_line(now - 2 * 86400, 10_000), '{"type":"other"}',
                                 _token_line(now - 3600, 11_000), _token_line(now - 60, 12_000)]) + "\n")
        os.utime(f0, (now - 60, now - 60))
        # thread 1: idle for 3 days, 5000 tokens then
        f1 = day / f"rollout-x-{self.TIDS[1]}.jsonl"
        f1.write_text(_token_line(now - 3 * 86400, 5_000) + "\n")
        os.utime(f1, (now - 3 * 86400, now - 3 * 86400))
        # not a rollout name: ignored
        (day / "notes.jsonl").write_text(_token_line(now, 99) + "\n")
        (home / f"thread-writer-locks/{self.TIDS[2]}.lock").write_text("")
        os.utime(home / f"thread-writer-locks/{self.TIDS[2]}.lock", (now - 200, now - 200))
        (home / "session_index.jsonl").write_text(
            json.dumps({"id": self.TIDS[0], "thread_name": "old name"}) + "\n"
            + json.dumps({"id": self.TIDS[0], "thread_name": "fix the panel"}) + "\n")
        return home, now

    def test_threads_tokens_and_payload(self):
        home, now = self._home()
        local = cq.local_threads(home, now)
        self.assertEqual(sorted((r["id"], r["title"], r["busy"]) for r in local),
                         [(self.TIDS[0], "fix the panel", False), (self.TIDS[2], "thread 019a0000", False)])
        web = cq.web_threads({"items": [
            {"id": "w1", "title": "chat", "update_time": _iso(now - 30).replace(".000Z", "")},
            {"id": "w-old", "title": "old", "update_time": "2020-01-01T00:00:00"},
            {"id": "w-num", "update_time": now - 120}, {"title": "no id"}]}, now)
        self.assertEqual([(w["id"], w["title"]) for w in web], [("w1", "chat"), ("w-num", "web chat")])
        threads = cq.combine_threads(local, web, now=now)
        self.assertEqual([t["id"] for t in threads], ["w1", self.TIDS[0], "w-num", self.TIDS[2]], "newest first")
        self.assertEqual(len(threads), 4)
        tokens = cq.TokenLedger().windows(home, now)
        self.assertEqual(tokens, {"5h": 2_000, "7d": 17_000})
        cases = {
            "main": (usage_reply([(18000, 30), (604800, 55)]), 70, 45),
            "order_swapped": (usage_reply([(604800, 55), (18000, 30)]), 70, 45),
            "5h_from_named_limit": (usage_reply([(604800, 10)], extra=[{"limit_name": "codex_other", "rate_limit": {
                "primary_window": {"used_percent": 80, "limit_window_seconds": 18000}}}]), 20, 90),
            "main_beats_named": (usage_reply([(18000, 30)], extra=[{"limit_name": "x", "rate_limit": {
                "primary_window": {"used_percent": 90, "limit_window_seconds": 18000}}}]), 70, -1),
            "clamped": (usage_reply([(18000, 130), (604800, -5)]), 0, 100),
            "nothing": ({"rate_limit": {}}, -1, -1),
        }
        for label, (reply, five, seven) in cases.items():
            self.assertEqual(cq.panel_payload(cq.read_limits(reply), threads, tokens),
                             {"conversations": 4, "primaryPercent": five, "secondaryPercent": seven,
                              "tokensPrimary": "2K", "tokensSecondary": "17K"}, label)
        self.assertEqual(cq.panel_payload([], [], {})["tokensPrimary"], "--")
        many = [{"id": str(i), "last_seen": 1} for i in range(500)]
        self.assertEqual(cq.panel_payload([], many, {})["conversations"], cq.CONVERSATION_CAP)
        self.assertEqual([cq.short_count(n) for n in (0, 999, 1000, 1250, 25_900, 7_351_500, 3 * 10 ** 9)],
                         ["0", "999", "1K", "1.2K", "25K", "7.3M", "3B"])
        self.assertEqual(cq.TokenLedger().windows(home / "nothing", now), {"5h": None, "7d": None})

    def test_ledger_reads_appended_lines_only(self):
        home, now = self._home()
        ledger = cq.TokenLedger()
        self.assertEqual(ledger.windows(home, now)["5h"], 2_000)
        f0 = next(home.glob(f"sessions/*/*/*/rollout-x-{self.TIDS[0]}.jsonl"))
        with open(f0, "a") as f:
            f.write(_token_line(now - 10, 12_500) + "\n" + '{"partial": ')
        self.assertEqual(ledger.windows(home, now)["5h"], 2_500)

    def test_held_writer_lock_marks_thread_busy(self):
        import fcntl
        home, now = self._home()
        lock = next((home / "thread-writer-locks").glob("*.lock"))
        os.utime(lock, (now - 86400, now - 86400))
        self.assertNotIn(self.TIDS[2], [r["id"] for r in cq.local_threads(home, now)], "stale, unheld lock")
        fd = os.open(lock, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(cq.writer_lock_held(lock))
            rec = [r for r in cq.local_threads(home, now) if r["id"] == self.TIDS[2]]
            self.assertEqual([r["busy"] for r in rec], [True])
        finally:
            os.close(fd)
        self.assertFalse(cq.writer_lock_held(lock))

    def _provider(self, home, get, web=False, clock=None):
        paths = type("P", (), {"codex_home": home})()
        p = cq.CodexQuotaProvider()
        p.env = ProviderEnv(paths=paths, runner=None, http_get_json=get, now=clock or time.time,
                            settings=lambda: {"agent": {"codex_web_conversations": web}})
        return p

    def test_missing_window_is_carried_until_it_resets(self):
        home, now = self._home()
        (home / "auth.json").write_text(json.dumps({"tokens": {"access_token": "t", "account_id": "a"}}))
        before = json.loads((home / "auth.json").read_text())
        replies = [usage_reply([(18000, 30), (604800, 50)]), usage_reply([(18000, 40)])]
        p = self._provider(home, lambda url, params, headers, timeout: replies.pop(0))
        self.assertEqual(p.status(force=True)["payload"]["secondaryPercent"], 50)
        st = p.status(force=True)
        self.assertEqual((st["payload"]["primaryPercent"], st["payload"]["secondaryPercent"]), (60, 50))
        self.assertTrue(st["windows"]["7d"].get("carried"))
        self.assertEqual(json.loads((home / "auth.json").read_text()), before, "auth.json never rewritten")

    def test_not_logged_in_and_manual_push(self):
        home, now = self._home()
        calls = []
        p = self._provider(home, lambda *a: calls.append(a) or {})
        st = p.status(force=True)
        self.assertEqual(calls, [])
        self.assertIn("not logged in", st["status"]["quota"])
        self.assertEqual(st["payload"]["primaryPercent"], -1)
        pushed = {"conversations": 1, "primaryPercent": 9, "secondaryPercent": 8, "tokensPrimary": "1K",
                  "tokensSecondary": "2K"}
        p.push(pushed)
        self.assertEqual(p.value()["payload"], pushed)
        self.assertEqual(p.status()["payload"], pushed)

    def test_web_request_has_honest_user_agent_and_can_be_turned_off(self):
        home, now = self._home()
        (home / "auth.json").write_text(json.dumps({"tokens": {"access_token": "t", "account_id": "a"}}))
        seen = []

        def get(url, params, headers, timeout):
            seen.append((url, headers))
            return usage_reply([(18000, 30)]) if url == cq.USAGE_URL else {"items": []}

        for enabled in (True, False):
            seen.clear()
            self._provider(home, get, web=enabled).status(force=True)
            web = [h for u, h in seen if u == cq.CONVERSATIONS_URL]
            self.assertEqual(len(web), 1 if enabled else 0)
            for _u, h in seen:
                self.assertTrue(h["User-Agent"].startswith("chaotic-pixel/"))
                self.assertNotIn("Mozilla", h["User-Agent"], "never a spoofed browser User-Agent")

# ---------------------------------------------------------------- FPS inputs
class StubSampler:
    """Stands in for the X Present / gamescope samplers: records calls, returns a fixed value."""

    def __init__(self, value=None):
        self.value, self.updates, self.stops, self.status = value, [], 0, "stub"
        self.starts = 0

    def update(self, *a, **k):
        self.updates.append((a, k))

    def stop(self):
        self.stops += 1

    def fps(self):
        return self.value

    def stats(self):
        return {"status": "stub", "fps": self.value}


class FakeConfig:
    def __init__(self, data):
        self.data = data

    def get(self, key, default=None):
        return self.data.get(key, default)


GODZILLA = "4251460"


class FpsTests(unittest.TestCase):
    def test_refresh_sources(self):
        ks = {"outputs": [{"enabled": True, "currentModeId": "3", "modes": [{"id": "3", "refreshRate": 143.98}]}]}
        self.assertEqual(fps.parse_kscreen(ks), 143.98)
        self.assertEqual(fps.parse_xrandr("eDP-1 connected\n   1920x1080     60.00*+  40.00\n"), 60.0)

    def test_gamescope_mode_and_xcreds_container(self):
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        proc.add(10, "steam", 1, {"DISPLAY": ":0", "XAUTHORITY": "/run/user/1000/xauth_abc"})
        proc.add(20, "pressure-vessel", 10, {"DISPLAY": ":0", "XAUTHORITY": "/run/user/1000/xauth_abc"},
                 mnt="mnt:[999]")
        proc.add(30, "game.exe", 20, {"SteamAppId": "570", "DISPLAY": ":99",
                                      "XAUTHORITY": "/run/pressure-vessel/Xauthority"}, mnt="mnt:[999]")
        (tmp / "run").mkdir()
        (tmp / "run/xauth_kde").write_text("")
        cands = fps.xcred_candidates(30, {"DISPLAY": ":0", "XAUTHORITY": "/run/user/1000/xauth_sess"},
                                     str(tmp / "proc"), str(tmp / "run"))
        # Desktop Mode: the game's own DISPLAY first, then host ancestors, session, xauth files
        self.assertEqual(cands[0]["display"], ":99")
        self.assertTrue(cands[0]["xauthority"].endswith("/30/root/run/pressure-vessel/Xauthority"))
        self.assertEqual(cands[1]["source"].split(" ")[0:2], ["host", "ancestor"])
        self.assertEqual(cands[1]["xauthority"], "/run/user/1000/xauth_abc")
        self.assertEqual(cands[2]["xauthority"], "/run/user/1000/xauth_sess")
        self.assertEqual(cands[3]["source"], "runtime xauth file")
        self.assertNotIn(None, [c["xauthority"] for c in cands], "no no-auth variants in Desktop Mode")
        self.assertEqual(fps.gamescope_mode(30, str(tmp / "proc"))[0], False)
        proc.add(40, "gamescope-wrap", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"})
        proc.add(41, "game2", 40, {"SteamAppId": "1"})
        gs, reason, name, pid = fps.gamescope_mode(41, str(tmp / "proc"))
        self.assertEqual((gs, name, pid), (True, "gamescope-0", 40))

    def test_xcreds_reject_relative_or_dotdot_game_xauthority(self):
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        proc.add(10, "steam", 1, {"DISPLAY": ":0"})
        for pid, value in ((30, "/run/../../../home/x/.Xauthority"), (31, "relative/Xauthority")):
            proc.add(pid, "game.exe", 10, {"SteamAppId": "570", "DISPLAY": ":1", "XAUTHORITY": value},
                     mnt="mnt:[9]")
            cands = fps.xcred_candidates(pid, {}, str(tmp / "proc"), str(tmp / "run"))
            game = [c for c in cands if c["display"] == ":1"]
            self.assertEqual([c["xauthority"] for c in game], [None], value)

    def test_xcreds_gaming_mode_order(self):
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        proc.add(10, "steam", 1, {"DISPLAY": ":0"})
        proc.add(30, "game.exe", 10, {"SteamAppId": "570", "DISPLAY": ":1",
                                      "XAUTHORITY": "/run/pressure-vessel/Xauthority"}, mnt="mnt:[9]")
        (tmp / "run").mkdir()
        (tmp / "run/xauth_kde").write_text("")
        x11 = tmp / "x11"
        x11.mkdir()
        for n in ("X0", "X1", "X2", "junk"):
            (x11 / n).write_text("")
        cands = fps.xcred_candidates(30, {"DISPLAY": ":0", "XAUTHORITY": "/run/user/1000/xauth_kde"},
                                     str(tmp / "proc"), str(tmp / "run"), gaming=True, x11_dir=str(x11))
        pairs = [(c["display"], c["xauthority"] is not None) for c in cands]
        self.assertEqual(pairs[0], (":1", True))
        self.assertEqual(pairs[1], (":1", False), "gamescope Xwayland has no -auth")
        self.assertEqual(pairs[2], (":0", False))      # host ancestor steam
        self.assertIn((":2", False), pairs)
        self.assertEqual(cands[-1]["source"], "systemd --user environment")
        self.assertNotIn("runtime xauth file", [c["source"] for c in cands])

    def _provider(self, tmp, config=None, environ=None, focus=None):
        p = fps.FpsProvider(proc=str(tmp / "proc"))
        runner = FakeRunner(script={("systemctl", "--user", "show-environment"): Result(0, b"DISPLAY=:0\n"),
                                    ("systemctl", "--user", "is-active"): Result(3, b"inactive\ninactive\n")})
        app = type("A", (), {"config": FakeConfig(config)})() if config is not None else None
        p.env = ProviderEnv(paths=type("P", (), {"home": tmp})(), runner=runner, settings=lambda: {}, app=app)
        p.environ = environ or {}
        (tmp / "run").mkdir(exist_ok=True)
        (tmp / "x11").mkdir(exist_ok=True)
        p.runtime_dir, p.x11_dir = str(tmp / "run"), str(tmp / "x11")
        self.focus_calls = []

        def reader(display, xauth):
            self.focus_calls.append((display, xauth))
            return dict(focus or {})
        p.focus_reader = reader
        p.present, p.gamescope = StubSampler(), StubSampler()
        self.addCleanup(p.stop)
        return p

    def _gaming_tree(self, tmp, game_env=None, cgroup=f"0::/user.slice/app-steam-app{GODZILLA}-123.scope\n"):
        proc = FakeProc(tmp / "proc")
        host = {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0", "DISPLAY": ":0"}
        proc.add(10, "steam", 1, host, start=10)
        proc.add(11, "reaper", 10, {**host, "SteamAppId": GODZILLA, "SteamGameId": GODZILLA}, start=20)
        proc.add(12, "steam-launch-wr", 11, {**host, "SteamAppId": GODZILLA}, start=21)
        proc.add(13, "pv-bwrap", 12, {"DISPLAY": ":1"}, mnt="mnt:[9]", start=22)
        proc.add(14, "GODZILLA.exe", 13, game_env if game_env is not None else {"DISPLAY": ":1"},
                 mnt="mnt:[9]", start=30, cgroup=cgroup, maps="7f00 r-xp /usr/lib/libvulkan.so.1\n")
        return proc

    def test_gaming_mode_tree_detected_by_inheritance(self):
        tmp = _util.mkdtemp(self)
        self._gaming_tree(tmp)
        scan = procscan.scan_games(str(tmp / "proc"))
        game = procscan.pick_game(scan.games, str(tmp / "proc"))
        self.assertEqual((game.pid, procscan.canonical_app_id(game.app_id, game.game_id), game.id_source),
                         (14, GODZILLA, "inherited"))
        self.assertEqual(game.renderer_libs, ["libvulkan"])
        kept = [c for c in scan.candidates if c["result"] == "kept"]
        self.assertEqual([c["pid"] for c in kept], [14])
        self.assertTrue(any(c["result"].startswith("filtered") for c in scan.candidates))

    def test_cgroup_only_detection(self):
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        proc.add(10, "steam", 1, {})
        proc.add(14, "GODZILLA.exe", 10, {}, environ_readable=False,
                 cgroup=f"0::/user.slice/user-1000.slice/app-steam-app{GODZILLA}-77.scope\n")
        scan = procscan.scan_games(str(tmp / "proc"))
        by_pid = {g.pid: g for g in scan.games}
        self.assertEqual((by_pid[14].app_id, by_pid[14].id_source), (GODZILLA, "cgroup"))
        self.assertGreaterEqual(scan.environ_unreadable, 1)
        self.assertEqual(procscan._stat_fields(14, str(tmp / "proc")), (10, 0))

    def test_kde_launched_steam_scope_is_not_a_game(self):
        """Steam started from the KDE menu runs in app-steam-<random>.scope; its helpers are no game."""
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        scope = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-steam-2415602305.scope\n"
        proc.add(100, "steam", 1, {}, cgroup=scope)
        proc.add(101, "x86_64-linux-gn", 100, {}, cgroup=scope)
        proc.add(102, "steamwebhelper", 100, {}, cgroup=scope)
        self.assertEqual(procscan.scan_games(str(tmp / "proc")).games, [])
        self.assertIsNone(procscan.pick_game(procscan.find_games(str(tmp / "proc")), str(tmp / "proc")))
        p = self._provider(tmp)
        v = p.poll()
        self.assertEqual(v["fps_source"], "display")

    def test_overlay_gl_does_not_make_a_stub_the_renderer(self):
        """Steam's overlay (preloaded everywhere, pulls in libGL) is no renderer evidence."""
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        ov = "x /home/deck/.local/share/Steam/ubuntu12_64/gameoverlayrenderer.so\nx /usr/lib/libGL.so.1\n"
        proc.add(40, "bootstrap", 1, {"SteamAppId": "570"}, start=50, maps=ov)
        proc.add(50, "game.exe", 1, {"SteamAppId": "570"}, start=100, maps=ov + "x /usr/lib/libvulkan.so.1\n")
        proc.add(60, "launcher.exe", 1, {"SteamAppId": "570"}, start=200, maps=ov)
        game = procscan.pick_game(procscan.find_games(str(tmp / "proc")), str(tmp / "proc"))
        self.assertEqual(game.pid, 50)
        proc2 = FakeProc(tmp / "proc2")
        proc2.add(40, "bootstrap", 1, {"SteamAppId": "570"}, start=50, maps=ov)
        proc2.add(60, "glgame", 1, {"SteamAppId": "570"}, start=200, maps=ov)
        game = procscan.pick_game(procscan.find_games(str(tmp / "proc2")), str(tmp / "proc2"))
        self.assertEqual(game.pid, 60, "no real renderer evidence: newest wins")

    def test_gaming_mode_env_unreadable_falls_back_to_gamescope_environment(self):
        tmp = _util.mkdtemp(self, short=True)
        proc = FakeProc(tmp / "proc")
        proc.add(14, "GODZILLA.exe", 1, {}, environ_readable=False, start=30,
                 cgroup=f"0::/user.slice/app-steam-app{GODZILLA}-77.scope\n")
        p = self._provider(tmp)
        p.session_gamescope = lambda: {"value": True, "why": "test"}
        (tmp / "run/gamescope-environment").write_text("DISPLAY=:0\nGAMESCOPE_WAYLAND_DISPLAY=gamescope-0\n")
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(tmp / "run/gamescope-0"))
        p.gamescope.value = 58.9
        v = p.poll()
        self.assertEqual((v["fps"], v["fps_source"], v["gamescope_mode"]), (59, "gamescope_control", True))
        (path, app), _ = p.gamescope.updates[-1]
        self.assertEqual((path, app), (str(tmp / "run/gamescope-0"), int(GODZILLA)))
        self.assertIn("gamescope-environment", p.debug["session"]["reason"])
        # Desktop Mode (session not gamescope): no fallback, never connects
        p2 = self._provider(tmp)
        v = p2.poll()
        self.assertFalse(v["gamescope_mode"])
        self.assertEqual(p2.gamescope.updates, [])

    def test_stop_during_poll_starts_no_sampler(self):
        tmp = _util.mkdtemp(self, short=True)
        self._gaming_tree(tmp)
        p = self._provider(tmp, focus={"GAMESCOPE_FOCUSED_APP_GFX": int(GODZILLA)})
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(tmp / "run/gamescope-0"))
        entered, release = threading.Event(), threading.Event()
        orig = p._focus

        def slow_focus(chain):
            entered.set()
            release.wait(5)
            return orig(chain)
        p._focus = slow_focus
        t = threading.Thread(target=p.poll)
        t.start()
        self.assertTrue(entered.wait(5))
        stopper = threading.Thread(target=p.stop)
        stopper.start()
        time.sleep(0.05)
        self.assertTrue(stopper.is_alive(), "stop() waits for the poll in flight")
        release.set()
        t.join(5)
        stopper.join(5)
        n_gs, n_x = len(p.gamescope.updates), len(p.present.updates)
        p._focus = orig
        p.poll()                     # a poll after stop() starts nothing
        self.assertEqual((len(p.gamescope.updates), len(p.present.updates)), (n_gs, n_x))
        p.start(p.env)
        p.poll()
        self.assertEqual(len(p.gamescope.updates), n_gs + 1)

    def test_non_dumpable_process_of_ours_is_still_scanned(self):
        """A non-dumpable process has a root-owned /proc/<pid> and an unreadable environ; the real uid
        in status says it is ours, and the id comes from the ancestor."""
        from unittest import mock
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        proc.add(11, "reaper", 1, {"SteamAppId": GODZILLA})
        proc.add(14, "GODZILLA.exe", 11, {}, environ_readable=False)
        (tmp / "proc/14/status").write_text(f"Name:\tGODZILLA.exe\nUid:\t{os.getuid()}\t{os.getuid()}\t0\t0\n")
        proc.add(15, "rootdaemon", 1, {"SteamAppId": "1"})
        (tmp / "proc/15/status").write_text("Name:\trootdaemon\nUid:\t0\t0\t0\t0\n")
        real = procscan._dir_uid
        with mock.patch.object(procscan, "_dir_uid",
                               lambda p: 0 if p.endswith(("/14", "/15")) else real(p)):
            scan = procscan.scan_games(str(tmp / "proc"))
        self.assertEqual([(g.pid, g.app_id, g.id_source) for g in scan.games], [(14, GODZILLA, "inherited")])
        self.assertEqual(scan.environ_unreadable, 1)

    def test_renderer_beats_newer_helper(self):
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        proc.add(50, "game.exe", 1, {"SteamAppId": "570"}, start=100, maps="x /usr/lib/wine/winevulkan.so\n")
        proc.add(60, "helper.exe", 1, {"SteamAppId": "570"}, start=200, maps="x /usr/lib/libc.so.6\n")
        proc.add(70, "crashpad_handler", 1, {"SteamAppId": "570"}, start=300)
        self.assertEqual(procscan._stat_fields(50, str(tmp / "proc")), (1, 100))
        game = procscan.pick_game(procscan.find_games(str(tmp / "proc")), str(tmp / "proc"))
        self.assertEqual(game.pid, 50)
        self.assertEqual(game.app_pids, {50, 60})

    def test_gaming_mode_connects_gamescope_with_the_game_app_id(self):
        tmp = _util.mkdtemp(self, short=True)
        self._gaming_tree(tmp)
        p = self._provider(tmp, focus={"GAMESCOPE_FOCUSED_APP_GFX": int(GODZILLA)})
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(tmp / "run/gamescope-0"))
        p.gamescope.value = 59.6
        v = p.poll()
        self.assertEqual((v["fps"], v["fps_source"], v["gamescope_mode"]), (60, "gamescope_control", True))
        (path, app), _ = p.gamescope.updates[-1]
        self.assertEqual((path, app), (str(tmp / "run/gamescope-0"), int(GODZILLA)))
        d = p.debug
        self.assertEqual(d["session"]["wayland_name"], "gamescope-0")
        self.assertEqual(d["game"]["id_source"], "inherited")
        self.assertEqual(d["game"]["wire_app_id"], int(GODZILLA))
        self.assertFalse(d["focus"]["focused_mismatch"])
        self.assertEqual(d["sources"]["order"], ["mangohud", "gamescope_control", "x_present"])
        self.assertEqual(d["never_opened"], ["mangoapp SysV queue", "gamescope stats FIFO"])
        self.assertEqual(self.focus_calls[-1][0], ":0", "focus atoms come from the Steam Xwayland")
        self.assertTrue(p.present.updates, "X Present runs alongside in Gaming Mode")

    def test_focus_mismatch_uses_the_tree_id(self):
        tmp = _util.mkdtemp(self, short=True)
        self._gaming_tree(tmp)
        p = self._provider(tmp, focus={"GAMESCOPE_FOCUSED_APP_GFX": 769, "GAMESCOPE_FOCUSED_APP": 769})
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(tmp / "run/gamescope-0"))
        p.poll()
        (path, app), _ = p.gamescope.updates[-1]
        self.assertEqual(app, int(GODZILLA))
        self.assertTrue(p.debug["focus"]["focused_mismatch"])
        self.assertEqual(p.debug["focus"]["GAMESCOPE_FOCUSED_APP_GFX"], 769)
        p.poll()
        self.assertEqual(len(self.focus_calls), 1, "focus atoms are read at most every 5 s")

    def test_desktop_never_connects_even_with_a_stale_socket(self):
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        proc.add(10, "steam", 1, {"DISPLAY": ":0"})
        proc.add(30, "game.exe", 10, {"SteamAppId": "570"})
        p = self._provider(tmp)
        (tmp / "run/gamescope-0").write_text("")      # left behind by an earlier Gaming Mode session
        p.gamescope = fps.GamescopeFrameSampler(connect=lambda *a: self.fail("must not connect"))
        v = p.poll()
        self.assertFalse(v["gamescope_mode"])
        self.assertEqual(p.gamescope.starts, 0)
        self.assertIsNone(p.gamescope.thread)
        self.assertEqual(p.debug["sources"]["order"], ["mangohud", "x_present"])
        self.assertEqual(self.focus_calls, [])

    def test_source_order_and_none(self):
        tmp = _util.mkdtemp(self, short=True)
        self._gaming_tree(tmp)
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(self._mk(tmp))
        for gsv, xpv, want in ((60.0, None, (60, "gamescope_control")), (None, 58.0, (58, "x_present")),
                               (60.0, 58.0, (60, "gamescope_control")), (None, None, (None, "none"))):
            p = self._provider(tmp)
            p.gamescope.value, p.present.value = gsv, xpv
            v = p.poll()
            self.assertEqual((v["fps"], v["fps_source"]), want)
        self.assertEqual(p.debug["chosen"], "none")

    def _mk(self, tmp):
        (tmp / "run").mkdir(exist_ok=True)
        return str(tmp / "run/gamescope-0")

    def test_off_switches(self):
        tmp = _util.mkdtemp(self, short=True)
        self._gaming_tree(tmp)
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(self._mk(tmp))
        p = self._provider(tmp, config={"fps_sources": {"mangohud": True, "gamescope_control": False,
                                                        "x_present": True}})
        p.gamescope.value, p.present.value = 60.0, 58.0
        v = p.poll()
        self.assertEqual(v["fps_source"], "x_present")
        self.assertEqual(p.debug["gamescope_control"]["status"], "disabled (config)")
        self.assertEqual(p.gamescope.updates, [])
        # the environment allow-list wins over config for this process
        p = self._provider(tmp, config={"fps_sources": {"gamescope_control": False}},
                           environ={"CHAOTIC_PIXEL_FPS_SOURCES": "gamescope_control"})
        p.gamescope.value, p.present.value = 60.0, 58.0
        v = p.poll()
        self.assertEqual(v["fps_source"], "gamescope_control")
        self.assertEqual(p.debug["sources"]["enabled"],
                         {"mangohud": False, "gamescope_control": True, "x_present": False})
        p = self._provider(tmp, environ={"CHAOTIC_PIXEL_FPS_NO_GAMESCOPE": "1"})
        p.gamescope.value, p.present.value = 60.0, None
        self.assertEqual(p.poll()["fps_source"], "none")

    def test_no_game_shows_refresh_and_stops_samplers(self):
        tmp = _util.mkdtemp(self)
        FakeProc(tmp / "proc").add(10, "steam", 1, {})
        p = self._provider(tmp)
        v = p.poll()
        self.assertEqual((v["fps"], v["fps_source"]), (60.0, "display"))
        self.assertGreaterEqual(p.gamescope.stops, 1)
        self.assertGreaterEqual(p.present.stops, 1)
        self.assertFalse(p.debug["session"]["session_gamescope"]["value"])

    def test_no_source_while_game_runs_is_none_not_refresh(self):
        tmp = _util.mkdtemp(self)
        proc = FakeProc(tmp / "proc")
        proc.add(30, "game.exe", 1, {"SteamAppId": "570"})
        p = self._provider(tmp)
        v = p.poll()
        self.assertEqual((v["fps"], v["fps_source"]), (None, "none"))
        self.assertEqual(p.debug["chosen"], "none")

    def test_session_env_is_cached(self):
        tmp = _util.mkdtemp(self)
        FakeProc(tmp / "proc").add(30, "game.exe", 1, {"SteamAppId": "570"})
        p = self._provider(tmp)
        for _ in range(3):
            p.poll()
        calls = [c for c in p.env.runner.calls if c[:3] == ["systemctl", "--user", "show-environment"]]
        self.assertEqual(len(calls), 1)

    def test_config_fps_sources_default_and_bad_value(self):
        from chaotic_pixel.core.config import Config
        tmp = _util.mkdtemp(self)
        (tmp / "config.json").write_text(json.dumps({"version": 1, "brightness": 40}))
        c = Config(tmp / "config.json")
        self.assertEqual(c.get("fps_sources"), {"mangohud": True, "gamescope_control": True, "x_present": True})
        self.assertEqual(c.get("brightness"), 40)
        (tmp / "config.json").write_text(json.dumps({"fps_sources": {"x_present": "yes", "bogus": 1}}))
        c = Config(tmp / "config.json")
        self.assertEqual(c.get("fps_sources")["x_present"], True)
        (tmp / "config.json").write_text(json.dumps({"fps_sources": {"x_present": False}}))
        self.assertEqual(Config(tmp / "config.json").get("fps_sources"),
                         {"mangohud": True, "gamescope_control": True, "x_present": False})

    def test_mangohud_csv(self):
        tmp = _util.mkdtemp(self)
        f = tmp / "game.exe_2026-11-14_10-00-00.csv"
        f.write_text("os,cpu,gpu\nLinux,x,y\nfps,frametime,cpu_load\n59.8,16.7,20\n61.2,16.3,21\n")
        v, why = fps.mangohud_fps([str(tmp)], "game.exe", time.time())
        self.assertEqual(v, 61.2)
        os.utime(f, (time.time() - 10, time.time() - 10))
        self.assertIsNone(fps.mangohud_fps([str(tmp)], "game.exe", time.time())[0])

    def test_mangohud_fifo_is_refused_without_blocking(self):
        tmp = _util.mkdtemp(self)
        os.mkfifo(tmp / "game.exe_2026-11-14_10-00-00.csv")
        t0 = time.monotonic()
        v, why = fps.mangohud_fps([str(tmp)], "game.exe", time.time())
        self.assertIsNone(v)
        self.assertIn("not a regular file", why)
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_provider_stop_does_not_wait_forever_on_a_stuck_poll(self):
        p = fps.FpsProvider()
        p.STOP_WAIT_S = 0.05
        p._poll_lock.acquire()       # a poll stuck in a system call
        try:
            t0 = time.monotonic()
            p.stop()
            self.assertTrue(p._stopped)
            self.assertLess(time.monotonic() - t0, 2.0)
        finally:
            p._poll_lock.release()


class PerfTests(unittest.TestCase):
    def test_cpu_deltas_and_cores(self):
        tmp = _util.mkdtemp(self)
        stat = tmp / "stat"
        stat.write_text("cpu  100 0 100 800 0 0 0 0\ncpu0 50 0 50 400 0 0 0 0\ncpu1 50 0 50 400 0 0 0 0\n")
        mem = tmp / "meminfo"
        mem.write_text("MemTotal: 1000 kB\nMemFree: 400 kB\nBuffers: 50 kB\nCached: 50 kB\nSReclaimable: 0 kB\n")
        p = PerfProvider(str(stat), str(mem), str(tmp / "nogpu*"))
        self.assertIsNone(p.poll())
        stat.write_text("cpu  150 0 150 900 0 0 0 0\ncpu0 100 0 100 400 0 0 0 0\ncpu1 50 0 50 500 0 0 0 0\n")
        v = p.poll()
        self.assertEqual(v["cpu"], 50.0)
        self.assertEqual(v["cpu_cores"], [100.0, 0.0])
        self.assertEqual(v["ram"], 50.0)
        self.assertIsNone(v["gpu"])


class MiscTests(unittest.TestCase):
    def test_power_lines(self):
        self.assertEqual(parse_line("/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (true,)"),
                         ("PrepareForSleep", True))
        self.assertEqual(parse_line("x org.freedesktop.login1.Manager.PrepareForShutdown (false,)"),
                         ("PrepareForShutdown", False))
        self.assertIsNone(parse_line("something else"))

    def test_power_monitor_sequence(self):
        from chaotic_pixel.core.power import PowerMonitor
        events = []
        pm = PowerMonitor(FakeRunner(), lambda s: events.append(("sleep", s)), lambda: events.append(("shutdown",)))
        for line in ("..PrepareForSleep (true,)", "..PrepareForSleep (false,)", "..PrepareForShutdown (true,)"):
            pm.handle(line)
        self.assertEqual(events, [("sleep", True), ("sleep", False), ("shutdown",)])

    def test_timezones(self):
        t = timeutil.local_now(0, "UTC+05:30")
        self.assertEqual((t.hour, t.minute), (5, 30))
        self.assertEqual(timeutil.local_now(0, "America/New_York").hour, 19)
        with self.assertRaises(ValueError):
            timeutil.resolve_tz("Nowhere/Land")
        std = timeutil.resolve_tz("America/New_York", auto_dst=False)
        self.assertEqual(std.utcoffset(None), dt.timedelta(hours=-5))

    def test_user_provider_plugin_loads_without_core_edit(self):
        tmp = _util.mkdtemp(self)
        (tmp / "battery.py").write_text(
            "from chaotic_pixel.data.base import Provider\n"
            "class Battery(Provider):\n    id = 'battery'\n    description = 'demo'\n    pushable = True\n")
        (tmp / "broken.py").write_text("raise RuntimeError('boom')\n")
        reg = ProviderRegistry(ProviderEnv(paths=None, runner=None, settings=lambda: {}), [], tmp)
        self.assertIn("battery", [d["id"] for d in reg.describe()])
        self.assertTrue(any("broken.py" in e for e in reg.load_errors))
        reg.get("battery").push({"percent": 80})
        self.assertEqual(reg.value("battery"), {"percent": 80})


class CanonicalAppId(unittest.TestCase):
    def test_zero_and_the_steam_client_are_not_games(self):
        self.assertEqual(procscan.canonical_app_id("4251460", ""), "4251460")
        self.assertEqual(procscan.canonical_app_id("0", "4251460"), "4251460")
        self.assertEqual(procscan.canonical_app_id("769", "4251460"), "4251460")
        for app, game in (("0", "0"), ("769", ""), ("", "769"), ("769", "769"), ("0", "769"), ("", "")):
            with self.subTest(app=app, game=game):
                self.assertEqual(procscan.canonical_app_id(app, game), "")
                self.assertFalse(procscan._has_ids(app, game))
        shortcut = str((3000000001 << 32) | 0x02000000)
        self.assertEqual(procscan.canonical_app_id("769", shortcut), shortcut)
        self.assertTrue(procscan._has_ids("769", shortcut))


if __name__ == "__main__":
    unittest.main()
