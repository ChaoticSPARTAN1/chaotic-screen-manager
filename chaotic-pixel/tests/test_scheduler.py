# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Refresh policy with a simulated clock, Do Not Disturb, automation, screens and badge slots."""

from __future__ import annotations

import datetime as dt
import unittest
from unittest.mock import Mock

from tests import _util  # noqa: F401
from chaotic_pixel.core.automation import Automation
from chaotic_pixel.core.config import SETTINGS_SCHEMA
from chaotic_pixel.core.hw import Content, encode_content
from chaotic_pixel.core.scheduler import Scheduler, damp
from chaotic_pixel.core.schema import validate
from chaotic_pixel.data.agents import AgentStore
from chaotic_pixel.devtools.fixtures import fixed_context
from chaotic_pixel.screens.content import draw_badge
from chaotic_pixel.screens.registry import BUILTIN_SCREENS, ScreenRegistry


class Clock:
    def __init__(self, start):
        self.t = start

    def __call__(self):
        return self.t


class FakeHw:
    def __init__(self):
        self.shown: list[Content] = []

    def show(self, content, force=False):
        self.shown.append(content)


class FakeProviders:
    def __init__(self, data):
        self.data = data

    def value(self, pid):
        return dict(self.data.get(pid, {}))

    def acquire(self, *a):
        pass

    def release(self, *a):
        pass


class FakeConfig:
    def __init__(self, **settings):
        self._s = validate(SETTINGS_SCHEMA, {"timezone": "UTC", **settings})

    @property
    def settings(self):
        return self._s

    def get(self, key, default=None):
        return default


class FakeOwner:
    conflict = None


class FakeApp:
    def __init__(self, screen="clock", data=None, **settings):
        self.config = FakeConfig(**settings)
        self.providers = FakeProviders(data or {})
        self.screens = ScreenRegistry(None)
        self.agents = AgentStore()
        self.owner = FakeOwner()
        self.hw = FakeHw()
        self.timers = None
        self.assets = None
        self.screen = screen

    def active_screen(self):
        return self.screen, {}

    def slow_tick(self):
        pass


def run(app, seconds, step=0.1, perf_fn=None):
    start = dt.datetime(2026, 11, 14, 10, 0, 30, tzinfo=dt.timezone.utc).timestamp()
    wall, mono = Clock(start), Clock(1000.0)
    s = Scheduler(app, clock=wall, mono=mono)
    t = 0.0
    while t < seconds:
        if perf_fn:
            app.providers.data["perf"] = perf_fn(t)
        s.tick()
        wall.t += step
        mono.t += step
        t += step
    return s


class RefreshPolicyTests(unittest.TestCase):
    def test_repaint_requested_during_render_reaches_the_next_upload(self):
        app = FakeApp("system")
        scheduler = Scheduler(app, clock=Clock(1000), mono=Clock(1000))
        app.hw.show = Mock(side_effect=lambda *a, **kw: scheduler.force(repaint=True))
        self.assertTrue(scheduler.tick())
        self.assertFalse(app.hw.show.call_args.kwargs["force"])
        app.hw.show.side_effect = None
        self.assertTrue(scheduler.tick())
        self.assertTrue(app.hw.show.call_args.kwargs["force"])
        self.assertFalse(scheduler.tick())
        scheduler.force()
        self.assertTrue(scheduler.tick())
        self.assertFalse(app.hw.show.call_args.kwargs["force"])

    def test_clock_uploads_once_per_minute(self):
        app = FakeApp("clock")
        run(app, 180)
        self.assertEqual(len(app.hw.shown), 4, "initial render + one per minute boundary, never one per second")
        first, second = app.hw.shown[0], app.hw.shown[1]
        self.assertEqual(len(first.frames), 60 - 30, "frame 0 is the landing second (30.0 s + 0.6 s -> 30)")
        self.assertIn(len(second.frames), (59, 60), "next minute starts at its landing second (0 or 1)")
        self.assertEqual(set(first.delays_ms), {1000})

    def test_animated_gif_budget(self):
        app = FakeApp("clock")
        run(app, 1)
        rep = encode_content(app.hw.shown[0])
        self.assertLessEqual(rep.bytes, 12 * 1024, f"clock animation {rep.bytes} B over the 12 KB target")
        dash = FakeApp("dashboard", data={"perf": {"cpu": 10, "gpu": 20, "ram": 30}, "fps": {"fps": 60}})
        run(dash, 1)
        self.assertLessEqual(encode_content(dash.hw.shown[0]).bytes, 32768)

    def test_static_screens_under_4kb(self):
        for sid in ("system", "weather", "countdown", "stopwatch", "codex_quota", "blank"):
            screen = ScreenRegistry(None).get(sid)
            content = screen.render(fixed_context(screen))
            self.assertLessEqual(encode_content(Content.still(content.frames[0])).bytes, 4096, sid)

    def test_metric_changes_and_do_not_disturb(self):
        def wobble(t):
            return {"cpu": 40 + (3 if int(t / 10) % 2 else 0), "gpu": 10, "ram": 50}
        app = FakeApp("system", data={"fps": {"fps": 60}}, do_not_disturb=False)
        run(app, 31, perf_fn=wobble)
        busy = len(app.hw.shown)
        self.assertEqual(busy, 4, "initial reading and three updates")
        calm = FakeApp("system", data={"fps": {"fps": 60}}, do_not_disturb=True)
        run(calm, 31, perf_fn=wobble)
        self.assertEqual(len(calm.hw.shown), 1, "changes below 6 points are held")
        self.assertEqual(damp({"cpu": 40}, {"cpu": 47}, 6)["cpu"], 47)

    def test_quiet_threshold_uses_last_rendered_reading(self):
        app = FakeApp("system", data={"perf": {"cpu": 10}}, do_not_disturb=True)
        clock = Clock(1000)
        scheduler = Scheduler(app, clock=clock, mono=clock)
        self.assertTrue(scheduler.tick())

        clock.t += 1
        app.providers.data["perf"]["cpu"] = 18
        self.assertFalse(scheduler.tick())
        clock.t += 9
        app.providers.data["perf"]["cpu"] = 14
        self.assertFalse(scheduler.tick(), "the 18% transient was never put on the dashboard")

        app.providers.data["perf"]["cpu"] = 17
        self.assertTrue(scheduler.tick())
        self.assertEqual(len(app.hw.shown), 2)

    def test_system_badge_keeps_dashboard_a_standalone_still(self):
        app = FakeApp("system")
        clock = Clock(1000)
        scheduler = Scheduler(app, clock=clock, mono=clock)
        self.assertTrue(scheduler.tick())
        original = app.hw.shown[-1].frames[0]
        for source in ("codex", "claude"):
            for state in ("working", "needs_input", "done", "error"):
                scheduler.badge = Mock(return_value={"state": state, "source": source})
                clock.t += 1
                self.assertTrue(scheduler.tick())
                content = app.hw.shown[-1]
                self.assertEqual(encode_content(content).frames, 1)
                x, y, w, h = app.screens.get("system").badge_slot
                self.assertTrue(content.frames[0].nonbackground_in(x, y, w, h))
                clean = content.frames[0].copy()
                clean.rect(x, y, w, h, (0, 0, 0))
                self.assertEqual(clean.buf, original.buf)

    def test_system_throttles_only_telemetry(self):
        app = FakeApp("system", data={"perf": {"cpu": 5}})
        clock = Clock(1000)
        s = Scheduler(app, clock=clock, mono=clock)
        s.badge = Mock(return_value=None)
        self.assertTrue(s.tick())
        clock.t += 0.5
        app.providers.data["perf"]["cpu"] = 20
        self.assertFalse(s.tick())
        s.badge.return_value = {"state": "done", "source": "test"}
        self.assertTrue(s.tick(), "a short-lived badge must appear before the next telemetry update")
        clock.t += 8.0
        s.badge.return_value = None
        self.assertTrue(s.tick(), "badge expiry must redraw promptly")
        clock.t += 1.0
        app.providers.data["perf"]["cpu"] = 30
        self.assertFalse(s.tick())
        app.owner.conflict = "device conflict"
        self.assertTrue(s.tick(), "warnings must appear promptly")
        clock.t += 1.0
        app.owner.conflict = None
        self.assertTrue(s.tick())
        clock.t += 9.0
        app.providers.data["perf"]["cpu"] = 40
        self.assertFalse(s.tick())
        clock.t += 1.0
        app.providers.data["perf"]["cpu"] = 60
        self.assertTrue(s.tick())
        self.assertFalse(s.tick())

    def test_rate_floor(self):
        def every_tick(t):
            return {"cpu": (t * 10) % 100, "gpu": 0, "ram": 0}
        app = FakeApp("system", data={"fps": {"fps": 60}})
        run(app, 5, perf_fn=every_tick)
        self.assertLessEqual(len(app.hw.shown), 5 * 4 + 1, "never more than 4 renders per second")


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {"enabled": True, "on_game_start": {"screen": "dashboard"}, "on_game_exit": {"action": "restore_previous"},
                    "per_app": {"1245620": {"screen": "system", "brightness": 60}}, "debounce_s": 5}
        self.screen = ["clock", {}]
        self.bright = [100]
        self.now = [0.0]

        def activate(sid, params):
            self.screen[:] = [sid, params]

        def setb(v):
            self.bright[0] = v
        self.auto = Automation(lambda: self.cfg, activate, setb, lambda: tuple(self.screen), lambda: self.bright[0],
                               clock=lambda: self.now[0])

    def test_start_exit_debounce_restore(self):
        self.auto.on_context(True, "570")
        self.assertEqual(self.screen[0], "dashboard")
        self.now[0] += 2
        self.auto.on_context(False, None)
        self.assertEqual(self.screen[0], "dashboard", "debounce: launcher hand-over does not flap")
        self.auto.on_context(True, "570")
        self.now[0] += 2
        self.auto.on_context(False, None)
        self.now[0] += 6
        self.auto.on_context(False, None)
        self.assertEqual(self.screen[0], "clock", "restored")

    def test_per_app_and_manual_wins(self):
        self.auto.on_context(True, "1245620")
        self.assertEqual((self.screen[0], self.bright[0]), ("system", 60))
        self.auto.note_manual()
        self.screen[:] = ["weather", {}]
        self.auto.on_context(False, None)
        self.now[0] += 10
        self.auto.on_context(False, None)
        self.assertEqual(self.screen[0], "weather", "manual set_screen during a game wins")

    def test_disabled_or_stock_owner(self):
        self.auto.on_context(True, "570", owner_is_chaotic=False)
        self.assertEqual(self.screen[0], "clock")
        self.cfg["enabled"] = False
        self.assertEqual(self.auto.test("570", True)["would"], [])


class ScreenTests(unittest.TestCase):
    def test_every_screen_renders_64x54(self):
        for cls in BUILTIN_SCREENS:
            s = cls()
            content = s.render(fixed_context(s))
            self.assertTrue(content.frames, cls.id)
            for f in content.frames:
                self.assertEqual((f.w, f.h), (64, 54), cls.id)

    def test_badge_slot_is_free_in_every_screen(self):
        for cls in BUILTIN_SCREENS:
            s = cls()
            x, y, w, h = s.badge_slot
            for f in s.render(fixed_context(s)).frames[:3]:
                if cls.id in ("custom", "text", "album"):
                    continue   # full-bleed user content: the badge is drawn on top by design
                self.assertFalse(f.nonbackground_in(x, y, w, h), f"{cls.id} draws into its badge slot {s.badge_slot}")
                if w > 1:
                    # the indicator must never touch text -> 1 px clear ring around the slot too
                    x0, y0 = max(0, x - 1), max(0, y - 1)
                    self.assertFalse(f.nonbackground_in(x0, y0, min(64, x + w + 1) - x0, min(54, y + h + 1) - y0),
                                     f"{cls.id}: content within 1 px of the badge slot {s.badge_slot}")
                    self.assertLessEqual(x + w, 64); self.assertLessEqual(y + h, 54)

    def test_agent_sprites(self):
        from chaotic_pixel.core.hw import Content
        from chaotic_pixel.gfx.canvas import Canvas
        from chaotic_pixel.screens.content import (BADGE_H, BADGE_W, CLAUDE_ORANGE, badge_sprite,
                                                   composite_badge)
        for source in ("claude", "codex"):
            for state in ("working", "needs_input", "done", "error"):
                frames, ms = badge_sprite(state, source)
                for fr in frames:
                    self.assertTrue(fr, (source, state))
                    self.assertTrue(all(0 <= x < BADGE_W and 0 <= y < BADGE_H for x, y, _ in fr), (source, state))
            working = badge_sprite("working", source)[0]
            self.assertGreaterEqual(len(working), 2, f"{source} animates while working")
            self.assertGreater(len({tuple(f) for f in working}), 1, f"{source} working frames differ")
            self.assertEqual(len(badge_sprite("done", source)[0]), 1, "done is still")
        self.assertTrue(all(c == CLAUDE_ORANGE for _, _, c in badge_sprite("working", "claude")[0][0]))
        still = Content.still(Canvas(), "x")
        out = composite_badge(still, (55, 1, 8, 5), "working", "claude")
        self.assertEqual(len(out.frames), len(badge_sprite("working", "claude")[0]))
        anim = Content([Canvas(), Canvas()], [500, 500], "a")
        out = composite_badge(anim, (55, 1, 8, 5), "working", "claude")
        self.assertEqual(sum(out.delays_ms), 1000, "animated screens keep their own timing")
        self.assertGreater(len(out.frames), 2, "split so the spinner still turns")

    def test_badge_draw(self):
        from chaotic_pixel.gfx.canvas import Canvas
        c = Canvas()
        draw_badge(c, (10, 10, 5, 5), "needs_input", "claude")
        self.assertEqual(c.get(10, 10), (255, 176, 32))
        draw_badge(c, (0, 0, 1, 1), "error", "codex")
        self.assertEqual(c.get(0, 0), (240, 60, 60))

    def test_free_text_elision_and_fallback(self):
        s = ScreenRegistry(None).get("playtime")
        frame = s.render(fixed_context(s)).frames[0]
        self.assertTrue(frame.nonbackground_in(0, 0, 64, 18))

    def test_user_screen_plugin(self):
        import tempfile
        from pathlib import Path
        tmp = _util.mkdtemp(self)
        (tmp / "hello.py").write_text(
            "from chaotic_pixel.screens.base import Screen\nfrom chaotic_pixel.gfx.canvas import Canvas\n"
            "class Hello(Screen):\n    id = 'hello'\n    name = 'Hello'\n"
            "    def render_still(self, ctx):\n        c = Canvas(); c.pixel(1, 1, (255, 0, 0)); return c\n")
        reg = ScreenRegistry(tmp)
        self.assertIn("hello", reg.ids())
        self.assertEqual(reg.get("hello").render(fixed_context(reg.get("hello"))).frames[0].get(1, 1), (255, 0, 0))


if __name__ == "__main__":
    unittest.main()
