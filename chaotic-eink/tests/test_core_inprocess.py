# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""In-process ChaoticCore tests on the simulated panel (no BLE, no network)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from chaotic_eink import config as config_mod, frames, paths, refresh, screens

from ._support import ScratchHome, env, needs_site

TZ = ZoneInfo("America/New_York")


def build_core():
    from chaotic_eink import daemon
    from chaotic_eink.transport import SimulatedPanel
    app, core, mods = daemon.build(dry_run=True, panel=SimulatedPanel(transfer_sec=0.0))
    return app, core, mods


class FakeLock:
    def __init__(self, clock):
        self.clock = clock
        self.busy_until = None

    def locked(self) -> bool:
        return self.busy_until is not None and self.clock() < self.busy_until


@needs_site
class Scheduler(unittest.TestCase):
    """0.2 s ticks for one simulated hour, 15 s transfers."""

    def simulate(self, core, *, seconds=3600, transfer=15.0, start=None):
        start = start or datetime(2026, 11, 14, 12, 0, 0, 100000, tzinfo=TZ)
        state = {"now": start}
        lock = FakeLock(lambda: state["now"])
        core._ble_lock = lock
        core._background_refresh_task = None
        core._latest_background_refresh_request = None
        fired = []

        def queue(key, target):
            fired.append(state["now"])
            lock.busy_until = state["now"] + timedelta(seconds=transfer)
            core._chaotic_last_sent[core._target_key(target)] = state["now"] + timedelta(seconds=transfer)

        core._queue_scheduled_refresh = queue

        async def run():
            ticks = int(seconds / 0.2)
            for _ in range(ticks):
                await core._scheduled_refresh_tick(state["now"])
                state["now"] += timedelta(seconds=0.2)

        asyncio.run(run())
        return fired

    def prepared_core(self, in_game: bool, live=60, in_game_interval=60):
        _app, core, _ = build_core()
        core.settings = core.settings or {}
        from chaotic_eink.shim import import_upstream
        main = import_upstream("main")
        core.settings = main._normalize_settings(main._load_settings())
        core.settings.update(auto_refresh=True, mode="dashboard", display_mode="single")
        core._device_connected = True
        core.cfg = config_mod.update({"refresh": {"live_interval_sec": live, "in_game_interval_sec": in_game_interval}})
        core.game_watch.current = {"app_id": "620"} if in_game else None
        return core

    def test_default_interval_sixty_per_hour_in_game(self):
        with ScratchHome():
            fired = self.simulate(self.prepared_core(True))
            self.assertEqual(len(fired), 60)
            self.assertTrue(all(f.second == 1 for f in fired), "fires on the :01 tick of each minute")

    def test_in_game_five_minutes_exactly_twelve(self):
        with ScratchHome():
            fired = self.simulate(self.prepared_core(True, in_game_interval=300))
            self.assertEqual(len(fired), 12)
            self.assertEqual(sorted({f.minute % 5 for f in fired}), [0])

    def test_game_exit_resumes_on_the_next_minute(self):
        with ScratchHome():
            core = self.prepared_core(True, in_game_interval=300)
            fired = self.simulate(core, seconds=400)            # 12:00 .. 12:06:40, in game
            core.game_watch.current = None
            more = self.simulate(core, seconds=120, start=datetime(2026, 11, 14, 12, 6, 40, tzinfo=TZ))
            self.assertEqual(len(fired), 2)
            exit_at = datetime(2026, 11, 14, 12, 6, 40, tzinfo=TZ)
            self.assertLess((more[0] - exit_at).total_seconds(), 61, "live cadence resumes within a minute")
            self.assertEqual(len(more), 3, "12:06:40 catch-up, then 12:07:01 and 12:08:01")

    def test_user_live_interval_and_no_game_throttle(self):
        with ScratchHome():
            fired = self.simulate(self.prepared_core(False, live=120))
            self.assertEqual(len(fired), 30)

    def test_chaotic_screen_with_120s_cadence_fires_every_bucket(self):
        with ScratchHome(), env(CHAOTIC_EINK_TEST="1"):
            core = self.prepared_core(False)
            core.cfg = config_mod.update({"active_screen": "dummy"}, allow_internal=True)
            core.settings["mode"] = "custom"
            self.assertEqual(core._get_active_display_target(), ("chaotic", "dummy"))
            fired = self.simulate(core)
            self.assertEqual(len(fired), 30)

    def test_fast_mode_streams_back_to_back(self):
        with ScratchHome():
            core = self.prepared_core(False)
            core.cfg = config_mod.update({"refresh": {"mode": "fast", "fast_min_gap_sec": 0}})
            start = time.monotonic()
            calls = []
            core._ble_lock = FakeLock(lambda: 0)
            core._queue_scheduled_refresh = lambda key, target: calls.append(key)
            asyncio.run(core._scheduled_refresh_tick(datetime.now(TZ)))
            core._chaotic_last_finished_mono = time.monotonic()
            core.cfg = config_mod.update({"refresh": {"fast_min_gap_sec": 30}})
            asyncio.run(core._scheduled_refresh_tick(datetime.now(TZ)))
            self.assertEqual(len(calls), 1, "min gap holds the second frame back")
            self.assertLess(time.monotonic() - start, 5)

    def test_fast_mode_static_target_backs_off(self):
        """A static screen in fast mode must not re-render every 0.2 s tick."""
        import types
        from unittest import mock
        from chaotic_eink import core as core_mod
        with ScratchHome():
            core = self.prepared_core(False)
            core.cfg = config_mod.update({"refresh": {"mode": "fast", "fast_min_gap_sec": 0}})
            clock = {"t": 1000.0}
            fake_time = types.SimpleNamespace(monotonic=lambda: clock["t"], time=time.time)
            wall0 = datetime(2026, 11, 14, 12, 0, 30, tzinfo=TZ).timestamp() - clock["t"]   # mid-minute start
            wall = lambda: datetime.fromtimestamp(wall0 + clock["t"], TZ)
            core._ble_lock = FakeLock(lambda: 0)
            raw = bytes(38880)
            core._chaotic_last_input = core._decorate(raw)   # panel already shows this frame
            renders = []

            async def render_identical():
                core._background_refresh_task = asyncio.current_task()
                try:
                    self.assertTrue(await core._send_prepared_bytes(raw))   # real identical-skip branch
                finally:
                    core._background_refresh_task = None

            async def run(seconds, start_ticks=0):
                pending = []
                core._queue_scheduled_refresh = lambda key, target: pending.append(key)
                for _ in range(int(seconds / 0.2)):
                    await core._scheduled_refresh_tick(wall())
                    while pending:
                        renders.append((wall(), pending.pop()))
                        await render_identical()
                    clock["t"] += 0.2

            with mock.patch.object(core_mod, "time", fake_time):
                asyncio.run(run(60))
                first_minute = len(renders)
                self.assertLessEqual(first_minute, 8, f"static fast target rendered {first_minute}x/min")
                self.assertGreaterEqual(first_minute, 4)
                renders.clear()
                window_start = wall().replace(second=0, microsecond=0)
                asyncio.run(run(120))
                self.assertLessEqual(len(renders), 4, "steady state: about one render per minute")
                # every new wall-clock minute (after :01) wakes a render, so a clock face is never late
                minutes = {r[0].replace(second=0, microsecond=0) for r in renders} - {window_start}
                self.assertGreaterEqual(len(minutes), 1)
                for minute in minutes:
                    first = min(r[0] for r in renders if r[0].replace(second=0, microsecond=0) == minute)
                    self.assertLess(first.second + first.microsecond / 1e6, 1.5, f"minute {minute} woke late: {first}")
                # a frame-update request (badge, game exit …) resets the back-off: next tick renders
                core._chaotic_loop = None
                core.request_frame_update("test")
                renders.clear()
                asyncio.run(run(0.4))
                self.assertEqual(len(renders), 1)

    def test_standby_parks_the_scheduler(self):
        """Standby (stock daemon answers, two_daemons) must not re-render every 0.2 s tick nor
        rewrite suppressed_frame.* each pass (seen in testing: ~600 renders / 120 s)."""
        import types
        from unittest import mock
        from chaotic_eink import core as core_mod
        for mode in ("scheduled", "fast"):
            with self.subTest(mode=mode), ScratchHome():
                core = self.prepared_core(False)
                core.cfg = config_mod.update({"refresh": {"mode": mode, "fast_min_gap_sec": 0}})
                # what the interlock leaves behind: owner, still "connected", transport blocked
                core.standby_reason = "the stock JSAUX daemon answers on port 39062"
                self.assertTrue(core.standby)
                clock = {"t": 5000.0}
                fake_time = types.SimpleNamespace(monotonic=lambda: clock["t"], time=time.time)
                wall0 = datetime(2026, 11, 14, 12, 0, 30, tzinfo=TZ).timestamp() - clock["t"]
                wall = lambda: datetime.fromtimestamp(wall0 + clock["t"], TZ)
                core._ble_lock = FakeLock(lambda: 0)
                frame = {"bytes": bytes(38880)}
                results, renders = [], []

                async def render():
                    core._background_refresh_task = asyncio.current_task()
                    try:
                        results.append(await core._send_prepared_bytes(frame["bytes"]))  # real standby branch
                    finally:
                        core._background_refresh_task = None

                async def run(seconds):
                    pending = []
                    core._queue_scheduled_refresh = lambda key, target: pending.append(key)
                    for _ in range(int(seconds / 0.2)):
                        await core._scheduled_refresh_tick(wall())
                        while pending:
                            renders.append(pending.pop())
                            await render()
                        clock["t"] += 0.2

                with mock.patch.object(core_mod, "time", fake_time), \
                        mock.patch.object(frames, "capture", wraps=frames.capture) as capture:
                    asyncio.run(run(120))
                    self.assertGreaterEqual(len(renders), 1, "a slow re-check still renders")
                    self.assertLessEqual(len(renders), 3, f"{mode}: {len(renders)} standby renders in 120 s")
                    self.assertEqual(core._chaotic_standby_renders, len(renders))
                    self.assertFalse(any(results), "nothing is sent in standby")
                    suppressed = paths.state_dir() / "suppressed_frame.png"
                    self.assertTrue(suppressed.exists())
                    self.assertEqual(capture.call_count, 1, "identical suppressed frames are written once")
                    mtime = suppressed.stat().st_mtime_ns
                    # a changed frame is recorded again (at the next re-check)
                    frame["bytes"] = bytes([0xFF]) * 38880
                    asyncio.run(run(61))
                    self.assertEqual(capture.call_count, 2)
                    self.assertTrue(suppressed.stat().st_mtime_ns >= mtime)
                    meta = json.loads((paths.state_dir() / "suppressed_frame.json").read_text())
                    self.assertTrue(meta.get("suppressed"))
                    # leaving standby: the very next tick queues a real refresh
                    core.standby_reason = ""
                    renders.clear()
                    pending = []
                    core._queue_scheduled_refresh = lambda key, target: pending.append(key)
                    clock["t"] += 1.0
                    asyncio.run(core._scheduled_refresh_tick(wall()))
                    self.assertEqual(len(pending), 1, f"{mode}: refresh resumes right after standby")

    def test_watchdog_restarts_a_dead_refresh_loop(self):
        """2026-11-15 01:07: a BLE drop stopped the loop, the next send reconnected, and the
        minute refresh never came back.  The watchdog must notice and restart it."""
        with ScratchHome():
            core = self.prepared_core(False)
            started = []
            core._sync_refresh_loop = lambda restart=False: started.append(restart)

            class Done:
                def done(self):
                    return True

            class Running:
                def done(self):
                    return False
            core._refresh_task = Done()
            self.assertTrue(core.refresh_loop_check())
            self.assertEqual(started, [False])
            core._refresh_task = Running()
            self.assertFalse(core.refresh_loop_check())
            core._refresh_task = None
            core._device_connected = False          # loop is not supposed to run: leave it
            self.assertFalse(core.refresh_loop_check())
            self.assertEqual(len(started), 1)

    def test_chaotic_screens_get_the_fresh_battery_redraw(self):
        """Battery redraw: upstream's post-query battery redraw covered only its own modes."""
        from chaotic_eink import battery
        from chaotic_eink.shim import import_upstream
        main = import_upstream("main")
        with ScratchHome():
            core = self.prepared_core(False)
            self.assertIn("screen:live", main.DISPLAY_BATTERY_RENDER_MODES)
            self.assertIn("dashboard", main.DISPLAY_BATTERY_RENDER_MODES)
            self.assertIn("screen:splash", main.DISPLAY_BATTERY_RENDER_MODES)
            at_42 = core._render_bytes("screen:note", {"data": {"_display_battery_snapshot": {"batteryPercent": 42}}})
            at_97 = core._render_bytes("screen:note", {"data": {"_display_battery_snapshot": {"batteryPercent": 97}}})
            self.assertIsNotNone(at_42)
            self.assertNotEqual(at_42, at_97, "the fresh value is drawn")
            battery.note_query(0)
            try:
                snap = main._with_display_battery_snapshot({}, 100, False)["_display_battery_snapshot"]
                self.assertIsNone(snap["batteryPercent"], "firmware 0 = unknown: shown as '--', not a cached 100")
            finally:
                battery.note_query(100)

    def test_fast_idle_backoff_curve(self):
        self.assertEqual([refresh.fast_idle_backoff(n, 60) for n in range(0, 8)],
                         [0.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0])
        self.assertEqual(refresh.fast_idle_backoff(3, 1), 2.0, "never below the 2 s floor")

    def test_upstream_poster_cadence_record(self):
        """Risk 28: what upstream's own 5-minute poster cadence does under 0.2 s ticks (recorded, not fixed)."""
        with ScratchHome():
            core = self.prepared_core(False)
            from chaotic_eink.shim import import_upstream
            main = import_upstream("main")
            core.settings.update(mode="timeline", single_module_id=1, game_time_display_mode="poster")
            core._get_active_display_target = lambda: ("game-time", 1)
            core._is_scheduled_refresh_target = lambda target: True
            fired = []
            state = {"now": datetime(2026, 11, 14, 12, 0, 0, 100000, tzinfo=TZ)}
            core._ble_lock = FakeLock(lambda: state["now"])
            core._queue_scheduled_refresh = lambda key, target: (fired.append(state["now"]),
                                                                 setattr(core, "_last_scheduled_refresh_key", key))
            core._last_scheduler_observed_at = None

            async def run():
                for _ in range(18000):
                    await main.EInkCore._scheduled_refresh_tick(core, state["now"])
                    state["now"] += timedelta(seconds=0.2)

            asyncio.run(run())
            UPSTREAM_POSTER_RESULT["per_hour"] = len(fired)
            import sys
            print(f"\n[risk 28] upstream 5-min poster cadence under 0.2 s ticks: {len(fired)} refreshes/hour "
                  f"(minutes: {sorted({f.minute for f in fired})[:13]})", file=sys.stderr)
            self.assertIsInstance(len(fired), int)


UPSTREAM_POSTER_RESULT: dict = {}


def _without_clock(value):
    """Control state minus wall-clock readings (they tick between two reads)."""
    import re
    if isinstance(value, dict):
        return {k: _without_clock(v) for k, v in value.items() if k not in ("now", "updated_at", "timestamp")}
    if isinstance(value, list):
        return [_without_clock(v) for v in value]
    if isinstance(value, str) and re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d", value):
        return "<time>"
    return value


@needs_site
class PreviewAndScreens(unittest.TestCase):
    def run_async(self, coro):
        return asyncio.new_event_loop().run_until_complete(coro)

    def test_preview_changes_no_state_and_equals_a_real_send(self):
        with ScratchHome() as home, env(CHAOTIC_EINK_FAKE_NETWORK="1", CHAOTIC_EINK_NO_GAME_WATCH="1"):
            _app, core, mods = build_core()
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(core._main())
                loop.run_until_complete(asyncio.sleep(0.5))
                self.assertTrue(core._device_connected)
                for _ in range(2):  # retry once if a minute boundary falls between send and preview
                    self.assertTrue(loop.run_until_complete(core.send_clock()))
                    sent = json.loads(paths.last_frame_meta().read_text())["sha256"]
                    settings_before = hashlib.sha256((paths.config_dir() / "settings.json").read_bytes()).hexdigest()
                    chaotic_before = (paths.chaotic_config_file().read_bytes() if paths.chaotic_config_file().exists() else b"")
                    meta_before = paths.last_frame_meta().read_bytes()
                    control_before = loop.run_until_complete(core.get_control_state())
                    info = loop.run_until_complete(core.chaotic_preview("clock"))
                    if info["sha256"] == sent:
                        break
                self.assertEqual(info["sha256"], sent, "preview bytes equal the bytes the panel received")
                for target in ("dashboard", "weather", "deck_status", "module:2", "module:7", "text", "screen:note"):
                    with self.subTest(target=target):
                        result = loop.run_until_complete(core.chaotic_preview(target, {"title": "t", "body": "b"}
                                                                              if target in ("text", "screen:note") else {}))
                        self.assertEqual(result["width"], 648)
                self.assertEqual(hashlib.sha256((paths.config_dir() / "settings.json").read_bytes()).hexdigest(), settings_before)
                self.assertEqual(paths.chaotic_config_file().read_bytes() if paths.chaotic_config_file().exists() else b"",
                                 chaotic_before)
                self.assertEqual(paths.last_frame_meta().read_bytes(), meta_before)
                control_after = loop.run_until_complete(core.get_control_state())
                self.assertEqual(_without_clock(control_before), _without_clock(control_after))
            finally:
                loop.run_until_complete(core._unload())
                loop.close()

    def test_chaotic_screen_lifecycle(self):
        with ScratchHome(), env(CHAOTIC_EINK_FAKE_NETWORK="1", CHAOTIC_EINK_NO_GAME_WATCH="1"):
            _app, core, _ = build_core()
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(core._main())
                loop.run_until_complete(asyncio.sleep(0.3))
                loop.run_until_complete(core.send_dashboard())
                self.assertTrue(loop.run_until_complete(core.chaotic_show_screen("note", {"title": "Hi", "body": "there"})))
                self.assertEqual(core._get_active_display_target(), ("chaotic", "note"))
                note_sha = json.loads(paths.last_frame_meta().read_text())["sha256"]
                self.assertTrue(loop.run_until_complete(core.refresh_now()))
                self.assertEqual(json.loads(paths.last_frame_meta().read_text())["sha256"], note_sha)
                # a stock setter cleanly takes over
                self.assertTrue(loop.run_until_complete(core.send_clock()))
                self.assertIsNone(config_mod.load()["active_screen"])
                # clear restores the previous stock target
                loop.run_until_complete(core.chaotic_show_screen("note", {"title": "Again", "body": ""}))
                agent_slot = {"mode": "dashboard", "display_mode": "single"}
                core._agent_restore_target, core._agent_takeover_active = agent_slot, True
                self.assertTrue(loop.run_until_complete(core.chaotic_clear_screen()))
                self.assertEqual(core.settings["mode"], "clock")
                self.assertIsNone(config_mod.load()["active_screen"])
                # an agent takeover in progress keeps its own saved target
                self.assertIs(core._agent_restore_target, agent_slot)
                self.assertTrue(core._agent_takeover_active)
                core._agent_restore_target, core._agent_takeover_active = None, False
            finally:
                loop.run_until_complete(core._unload())
                loop.close()

    def test_explicit_auto_refresh_off_sticks(self):
        with ScratchHome(), env(CHAOTIC_EINK_FAKE_NETWORK="1", CHAOTIC_EINK_NO_GAME_WATCH="1"):
            _app, core, _ = build_core()
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(core._main())
                self.assertTrue(core.settings["auto_refresh"], "keep-alive turned it on at start")
                loop.run_until_complete(core.set_auto_refresh(False))
                loop.run_until_complete(core.save_settings({"display_time_format": "24"}))
                loop.run_until_complete(core.send_clock())
                self.assertFalse(core.settings["auto_refresh"])
            finally:
                loop.run_until_complete(core._unload())
                loop.close()
            _app, core2, _ = build_core()   # "restart"
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(core2._main())
                self.assertFalse(core2.settings["auto_refresh"])
                loop.run_until_complete(core2.set_auto_refresh(True))
                self.assertTrue(config_mod.load()["keep_auto_refresh"])
            finally:
                loop.run_until_complete(core2._unload())
                loop.close()

    def test_badge_overlay_is_drawn_and_idempotent(self):
        with ScratchHome():
            blank = bytes([0xFF]) * frames.FRAME_BYTES
            once = frames.overlay_badge(blank, "working", provider="Claude")
            self.assertNotEqual(once, blank)
            self.assertEqual(frames.overlay_badge(once, "working", provider="Claude"), once)
            for state in frames.BADGE_STATES:
                for position in frames.BADGE_POSITIONS:
                    self.assertNotEqual(frames.overlay_badge(blank, state, position=position), blank)
            self.assertEqual(frames.overlay_badge(blank, None), blank)

    def _ink_bbox(self, data, region):
        image = frames.to_image(data).crop(region).convert("L")
        box = image.point(lambda v: 255 if v < 128 else 0).getbbox()
        return None if box is None else (box[0] + region[0], box[1] + region[1], box[2] + region[0], box[3] + region[1])

    def test_status_badge_fits_its_slot_for_every_label(self):
        """badge left of the battery, never over content or the battery."""
        blank = bytes([0xFF]) * frames.FRAME_BYTES
        left, top, right, bottom = frames.STATUS_SLOT
        for state in frames.BADGE_STATES:
            for provider in ("claude", "codex", "CLAUDECODE"):   # 8-char provider cap
                with self.subTest(state=state, provider=provider):
                    out = frames.decorate(blank, brand=False, state=state, provider=provider)
                    box = self._ink_bbox(out, (0, 0, frames.WIDTH, frames.HEIGHT))
                    self.assertGreaterEqual(box[0], left)          # clear of the calendar title (x 453)
                    self.assertLessEqual(box[2], right + 1)       # clear of the battery (x 588)
                    self.assertGreaterEqual(box[1], top)
                    self.assertLessEqual(box[3], bottom + 1)
                    self.assertEqual(frames.decorate(out, brand=False, state=state, provider=provider), out)

    def test_brand_mark_stays_in_top_strip_and_is_idempotent(self):
        blank = bytes([0xFF]) * frames.FRAME_BYTES
        once = frames.decorate(blank, brand=True, state=None)
        box = self._ink_bbox(once, (0, 0, frames.WIDTH, frames.HEIGHT))
        self.assertIsNotNone(box)
        self.assertGreaterEqual(box[1], 2)        # bezel hides rows 0-1
        self.assertLessEqual(box[3], 14)          # calendar title starts at y 16, perf header at 22
        self.assertLess(box[2], 120)
        self.assertEqual(frames.decorate(once, brand=True, state=None), once)
        self.assertEqual(frames.decorate(blank, brand=False, state=None), blank)


class RefreshPolicyPure(unittest.TestCase):
    def test_plans(self):
        cfg = {"refresh": dict(config_mod.DEFAULTS["refresh"])}
        stock = {("dashboard", None): 60, ("weather", None): 14400, ("custom", None): None, ("module", 7): None}
        state = {"game": False}
        policy = refresh.RefreshPolicy(lambda: cfg, lambda t: stock.get(t), lambda: state["game"])
        self.assertEqual(policy.plan(("dashboard", None)).cadence, 60)
        self.assertEqual(policy.plan(("weather", None)).cadence, 14400)
        self.assertIsNone(policy.plan(("custom", None)))
        cfg["refresh"]["live_interval_sec"] = 30
        self.assertEqual(policy.plan(("dashboard", None)).cadence, 30)
        state["game"] = True
        cfg["refresh"]["in_game_interval_sec"] = 300
        self.assertEqual(policy.plan(("dashboard", None)).cadence, 300)
        cfg["refresh"]["mode"] = "fast"
        self.assertTrue(policy.plan(("dashboard", None)).fast)
        self.assertTrue(policy.plan(("module", 7)).fast, "agent screen can stream in fast mode")
        self.assertIsNone(policy.plan(("custom", None)))

    def test_buckets_are_local_wall_clock(self):
        plan = refresh.RefreshPlan(300, False)
        at = datetime(2026, 11, 14, 12, 4, 59, tzinfo=TZ)
        self.assertFalse(refresh.scheduled_due(plan, at, at - timedelta(seconds=30)))
        self.assertFalse(refresh.scheduled_due(plan, at + timedelta(seconds=1.5), at), "guard: not before :01")
        self.assertTrue(refresh.scheduled_due(plan, at + timedelta(seconds=2.5), at))

    def test_config_validation(self):
        with ScratchHome():
            with self.assertRaises(config_mod.ConfigError):
                config_mod.update({"refresh": {"mode": "warp"}})
            with self.assertRaises(config_mod.ConfigError):
                config_mod.update({"refresh": {"live_interval_sec": 5}})
            with self.assertRaises(config_mod.ConfigError):
                config_mod.update({"active_screen": "note"})
            self.assertEqual(config_mod.update({"refresh": {"mode": "fast"}})["refresh"]["mode"], "fast")
            self.assertEqual(config_mod.load()["refresh"]["live_interval_sec"], 60)

    def test_screen_registry(self):
        listing = {s["id"] for s in screens.listing()}
        self.assertTrue({"note", "image", "attention"} <= listing)
        with env(CHAOTIC_EINK_TEST=None):
            self.assertNotIn("dummy", {s["id"] for s in screens.listing()})
        with self.assertRaises(screens.ScreenError):
            screens.validate_options(screens.get("note"), {"bogus": 1})


@needs_site
class ThemeOffTheLoop(unittest.TestCase):
    """The shared theme file is only read in worker threads, never on the daemon's event loop."""

    def test_config_and_album_page_read_the_theme_in_a_thread(self):
        from aiohttp.test_utils import TestClient, TestServer
        from unittest import mock
        from chaotic_eink import theme
        orig = theme.configured
        reads = []

        def guarded(stored=None):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                reads.append("thread")
                return orig(stored)
            raise AssertionError("shared theme file read on the event loop")

        with ScratchHome(), env(CHAOTIC_EINK_FAKE_NETWORK="1", CHAOTIC_EINK_NO_GAME_WATCH="1"):
            app, core, _mods = build_core()

            async def run():
                with mock.patch.object(config_mod.theme_mod, "configured", guarded), \
                        mock.patch.object(theme, "configured", guarded):
                    await core.chaotic_set_config({"ui": {"theme": "light"}})
                    self.assertEqual((await core.chaotic_get_config())["ui"]["theme"], "light")
                    core._update_cfg({"active_screen": None}, allow_internal=True)
                    self.assertEqual(core.cfg["ui"]["theme"], "light", "internal writes keep the resolved theme")
                    client = TestClient(TestServer(app))
                    await client.start_server()
                    try:
                        reply = await client.get("/ui/albums/")
                        self.assertEqual(reply.status, 200)
                        self.assertIn('data-theme="light"', await reply.text())
                    finally:
                        await client.close()
            asyncio.new_event_loop().run_until_complete(run())
        self.assertGreaterEqual(len(reads), 3)
