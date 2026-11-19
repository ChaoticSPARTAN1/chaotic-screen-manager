# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Dashboard top rows: "FPS" and its number sit together top-right; the time
row carries the weather icon + temperature; nothing touches the badge or the clock."""
from __future__ import annotations

import copy
import unittest

from tests import _util  # noqa: F401
from chaotic_pixel.devtools import fixtures
from chaotic_pixel.gfx.fonts import SMALL, TINY
from chaotic_pixel.screens.clocks import DashboardScreen


def render(settings=None, fps=58, temp_c=11.0, source="mangohud"):
    data = copy.deepcopy(fixtures.FIXED_DATA)
    data["fps"]["fps"], data["fps"]["fps_source"] = fps, source
    data["weather"]["current"]["temp_c"] = temp_c
    saved = fixtures.FIXED_DATA
    fixtures.FIXED_DATA = data
    try:
        s = DashboardScreen()
        ctx = fixtures.fixed_context(s, settings=settings)
        return s, s.render_base(ctx)
    finally:
        fixtures.FIXED_DATA = saved


def cols_lit(c, y0, y1):
    return sorted({x for x in range(64) for y in range(y0, y1) if c.get(x, y) != (0, 0, 0)})


class DashboardLayoutTests(unittest.TestCase):
    def test_fps_block_is_top_right_and_clear_of_the_badge(self):
        for fps in (58, 144, 240, None):
            s, c = render(fps=fps)
            bx, _by, bw, _bh = s.badge_slot
            right_of_badge = [x for x in cols_lit(c, 0, 7) if x > bx + bw]
            self.assertTrue(right_of_badge, fps)
            self.assertGreaterEqual(min(right_of_badge), bx + bw + 2, f"fps={fps} touches the badge ring")
            self.assertGreaterEqual(max(right_of_badge), 61, "right-aligned (some glyphs end in a blank column)")

    def test_hz_label_when_source_is_display(self):
        _s, c_fps = render(source="mangohud")
        _s, c_hz = render(source="display")
        self.assertNotEqual(cols_lit(c_fps, 0, 7), cols_lit(c_hz, 0, 7))

    def test_weather_block_keeps_the_clock_font(self):
        """100 F: never the tiny font when the clock font fits, with or without the icon."""
        end_10_42pm = 1 + SMALL.measure("10:42") + 1 + TINY.measure("PM")
        icon_x, text_x, font, _ = DashboardScreen.weather_block(end_10_42pm, "11°")
        self.assertIs(font, SMALL)
        self.assertIsNotNone(icon_x)
        self.assertGreaterEqual(icon_x, end_10_42pm + DashboardScreen.TIME_GAP)
        icon_x, text_x, font, _ = DashboardScreen.weather_block(end_10_42pm, "100°")
        self.assertIs(font, SMALL)
        self.assertIsNone(icon_x, "too wide with the icon: the temperature stays big, the icon goes")
        self.assertGreaterEqual(text_x, end_10_42pm + DashboardScreen.TIME_GAP)
        end_7_34am = 1 + SMALL.measure("7:34") + 1 + TINY.measure("AM")
        icon_x, _t, font, _ = DashboardScreen.weather_block(end_7_34am, "100°")
        self.assertEqual((font, icon_x is not None), (SMALL, True), "single-digit hour: icon and 100°")
        self.assertEqual(DashboardScreen.weather_block(60, "100°"), (57, None, None, None))

    def test_default_unit_is_fahrenheit(self):
        from chaotic_pixel.core.config import SETTINGS_SCHEMA
        from chaotic_pixel.core.schema import validate
        self.assertEqual(validate(SETTINGS_SCHEMA, {})["temperature_unit"], "fahrenheit")

    def test_time_row_has_a_gap_before_the_weather(self):
        for settings, temp in (({}, 11.0), ({"temperature_unit": "fahrenheit"}, 38.0), ({}, 40.0),
                               ({"temperature_unit": "fahrenheit"}, -23.0), ({"time_format": "24h"}, 11.0)):
            _s, c = render(settings=settings, temp_c=temp)
            xs = cols_lit(c, 9, 16)
            gaps = [b - a - 1 for a, b in zip(xs, xs[1:])]
            self.assertGreaterEqual(max(gaps), DashboardScreen.TIME_GAP, (settings, temp))
            self.assertGreaterEqual(max(xs), 61, "weather block is right-aligned")


if __name__ == "__main__":
    unittest.main()
