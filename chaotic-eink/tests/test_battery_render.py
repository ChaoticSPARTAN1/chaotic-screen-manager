# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Battery icon on Chaotic frames versus the stock JSAUX drawing (render level, no panel)."""
from __future__ import annotations

import asyncio
import unittest

from chaotic_eink import frames, paths, screens

from ._support import ScratchHome, env, needs_site

LEVELS = (100, 97, 90, 50, 15, 0, None)
PANEL_BATTERY = 87


def build_core():
    from chaotic_eink import daemon
    from chaotic_eink.transport import SimulatedPanel
    _app, core, _ = daemon.build(dry_run=True, panel=SimulatedPanel(transfer_sec=0.0, battery=PANEL_BATTERY))
    return core


def upstream():
    from chaotic_eink.shim import import_upstream
    return import_upstream("main")


def box_region(main):
    x0, y0, x1, y1 = main.DISPLAY_BATTERY_BOX
    return (x0, y0, x1 + 1, y1 + 1)


def stock_box(main, percent, charging=False):
    """The battery box exactly as stock draws it: stock's own function on a white frame."""
    main._ensure_pillow()
    image = main.Image.new("RGB", (main.SCREEN_W, main.SCREEN_H), "white")
    snapshot = main._with_display_battery_snapshot({}, percent, charging)["_display_battery_snapshot"]
    main._draw_display_battery(image, main.ImageDraw.Draw(image), snapshot)
    return frames.to_image(main._prepare(image)).crop(box_region(main)).tobytes()


def frame_box(main, data):
    return frames.to_image(data).crop(box_region(main)).tobytes()


def note_image(main, core, title="Pushed", body="text"):
    module = screens.get("note")
    ctx = screens.Context(main=main, core=core, options=screens.validate_options(module, {"title": title, "body": body}),
                          now=main.display_now(main.with_context({}, core.settings)))
    main._ensure_pillow()
    return module.render(ctx)


def ink_outside(main, a, b):
    """Pixels that differ between two frames outside the battery box."""
    ia, ib = frames.to_image(a).copy(), frames.to_image(b).copy()
    for image in (ia, ib):
        image.paste(0, box_region(main))
    return sum(1 for x, y in zip(ia.tobytes(), ib.tobytes()) if x != y)


@needs_site
class BatteryMatchesStock(unittest.TestCase):
    def setUp(self):
        self.home = ScratchHome()
        self.home.__enter__()
        self.main = upstream()
        self.core = build_core()
        self.core.badge = {"state": None, "provider": ""}

    def tearDown(self):
        from chaotic_eink import battery
        battery.note_query(100, now=0)          # leave no 'unknown' state behind
        self.home.__exit__(None, None, None)

    def test_chaotic_box_equals_stock_for_every_level(self):
        for percent in LEVELS:
            with self.subTest(percent=percent):
                image = self.core._with_battery(note_image(self.main, self.core), percent=percent)
                data = self.main._prepare(image)
                self.assertEqual(frame_box(self.main, data), stock_box(self.main, percent))

    def test_charging_flag_is_a_no_op_like_stock(self):
        """Stock V1.3 never draws its charging bolt: the protocol has no charging flag."""
        for percent in LEVELS:
            with self.subTest(percent=percent):
                self.assertEqual(stock_box(self.main, percent, True), stock_box(self.main, percent, False))
        self.assertFalse(self.core._display_charging_for_render())

    def test_disconnected_shows_dashes_like_stock(self):
        self.core._device_connected = False
        self.core._display_battery_percent = 90          # stale cache from an earlier session
        self.assertIsNone(self.core._pending_display_battery_state()[0], "stock's pre-send state")
        data, _ = self.core._chaotic_frame(note_image(self.main, self.core))
        self.assertEqual(frame_box(self.main, data), stock_box(self.main, None))
        self.assertNotEqual(frame_box(self.main, data), stock_box(self.main, 90))

    def test_connected_shows_the_cached_value_like_stock(self):
        self.core._device_connected = True
        self.core._display_battery_percent = 90
        data, _ = self.core._chaotic_frame(note_image(self.main, self.core))
        self.assertEqual(frame_box(self.main, data), stock_box(self.main, 90))

    def test_connected_before_first_reading_shows_dashes_not_zero(self):
        self.core._device_connected = True
        self.core._display_battery_percent = None
        self.core.device_info = None
        data, _ = self.core._chaotic_frame(note_image(self.main, self.core))
        self.assertEqual(frame_box(self.main, data), stock_box(self.main, None))

    def test_firmware_zero_still_shows_dashes(self):
        from chaotic_eink import battery
        self.core._device_connected = True
        self.core._display_battery_percent = 90
        battery.note_query(0)
        data, _ = self.core._chaotic_frame(note_image(self.main, self.core))
        self.assertEqual(frame_box(self.main, data), stock_box(self.main, None))

    def test_post_query_redraw_repaints_only_the_battery(self):
        """The redraw draws the fresh value on the image the frame was rendered from: same bytes
        as a full render at that value, nothing outside the box changes, no second render."""
        self.core._device_connected = False
        image = note_image(self.main, self.core)
        data, payload = self.core._chaotic_frame(image.copy())
        for mode in ("text", "screen:note", "screen:splash", "screen:live"):
            self.assertIn(mode, self.main.DISPLAY_BATTERY_RENDER_MODES)
        for percent in LEVELS:
            with self.subTest(percent=percent):
                fresh = dict(payload, data=self.main._with_display_battery_snapshot({}, percent, False))
                redrawn = self.core._render_bytes("text", fresh)
                full = self.core._decorate(self.main._prepare(self.core._with_battery(image.copy(), percent=percent)))
                self.assertEqual(redrawn, full)
                self.assertEqual(frame_box(self.main, redrawn), stock_box(self.main, percent))
                self.assertEqual(ink_outside(self.main, redrawn, data), 0)


@needs_site
class SentFramesCarryTheFreshValue(unittest.TestCase):
    """Through upstream's real send path on the simulated panel (battery 87)."""

    def test_push_text_and_screens_show_the_queried_battery(self):
        with ScratchHome(), env(CHAOTIC_EINK_FAKE_NETWORK="1", CHAOTIC_EINK_NO_GAME_WATCH="1"):
            core = build_core()
            main = upstream()
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(core._main())
                loop.run_until_complete(asyncio.sleep(0.3))
                core.badge = {"state": None, "provider": ""}
                for label, send in (
                        ("push text", lambda: core.chaotic_push_text("T", "B", hold=False)),
                        ("note screen", lambda: core.chaotic_show_screen("note", {"title": "Hi", "body": "x"}))):
                    with self.subTest(label):
                        core._device_connected = False            # rendered before the link is up
                        core._display_battery_percent = 55        # stale cache
                        self.assertTrue(loop.run_until_complete(send()))
                        sent = paths.last_frame_png()
                        main._ensure_pillow()
                        box = main.Image.open(sent).convert("1").crop(box_region(main)).tobytes()
                        self.assertEqual(box, stock_box(main, PANEL_BATTERY))
            finally:
                loop.run_until_complete(core._unload())
                loop.close()


@needs_site
class AgentModuleBadge(unittest.TestCase):
    def test_no_status_pill_on_the_stock_agent_module(self):
        with ScratchHome():
            core = build_core()
            main = upstream()
            core.badge = {"state": "working", "provider": "claude"}
            blank = bytes([0xFF]) * frames.FRAME_BYTES
            left, top, right, bottom = frames.STATUS_SLOT
            slot = (left, top, right + 1, bottom + 1)
            clean = frames.to_image(blank).crop(slot).tobytes()
            agent = core._decorate(blank, "module", {"module_id": main.AGENT_MODULE_ID, "data": {}})
            self.assertEqual(frames.to_image(agent).crop(slot).tobytes(), clean, "agent module: slot untouched")
            other = core._decorate(blank, "module", {"module_id": 3, "data": {}})
            self.assertNotEqual(frames.to_image(other).crop(slot).tobytes(), clean, "other modules keep the pill")
            self.assertNotEqual(frames.to_image(core._decorate(blank)).crop(slot).tobytes(), clean)
            core.cfg["agent"] = dict(core.cfg.get("agent", {}), badge_position="bottom-left")
            corner = core._decorate(blank, "module", {"module_id": main.AGENT_MODULE_ID, "data": {}})
            self.assertNotEqual(corner, blank, "a corner badge does not collide with the clock: it stays")

    def test_stock_agent_frame_sent_without_pill_keeps_its_clock(self):
        with ScratchHome():
            core = build_core()
            main = upstream()
            core.settings = main._normalize_settings(main._load_settings())
            payload = {"module_id": main.AGENT_MODULE_ID,
                       "data": main._with_display_battery_snapshot({"state": "working"}, 90, False)}
            core.badge = {"state": None, "provider": ""}
            plain = core._render_bytes("module", payload)
            core.badge = {"state": "working", "provider": "claude"}
            with_badge_state = core._render_bytes("module", payload)
            self.assertIsNotNone(plain)
            self.assertEqual(ink_outside(main, plain, with_badge_state), 0)


if __name__ == "__main__":
    unittest.main()
