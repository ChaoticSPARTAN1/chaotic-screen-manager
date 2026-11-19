# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""E-Ink FPS box: the Pixel's measured in-game FPS when available, else the refresh rate."""
from __future__ import annotations

import unittest

from chaotic_eink import game


class PixelGameFps(unittest.TestCase):
    def setUp(self):
        game._PIXEL_FPS.update(at=-1e9, value=None, source="")

    def test_uses_measured_game_fps(self):
        v = game.pixel_game_fps(fetch=lambda: {"fps": 143.6, "fps_source": "x_present"}, clock=lambda: 100.0)
        self.assertEqual(v, 144)
        self.assertEqual(game._PIXEL_FPS["source"], "pixel:x_present")

    def test_gamescope_frame_timing_is_game_fps(self):
        """Gaming Mode: the Pixel measures through gamescope_control; the FPS box takes it."""
        v = game.pixel_game_fps(fetch=lambda: {"fps": 59.7, "fps_source": "gamescope_control"}, clock=lambda: 50.0)
        self.assertEqual(v, 60)
        self.assertEqual(game._PIXEL_FPS["source"], "pixel:gamescope_control")
        self.assertEqual(game.fps_source(), "pixel:gamescope_control")

    def test_unknown_or_none_source_is_rejected(self):
        for source in ("gamescope", "stats_fifo", "none", "", None):
            game._PIXEL_FPS.update(at=-1e9, value=None, source="")
            self.assertIsNone(game.pixel_game_fps(fetch=lambda s=source: {"fps": 60, "fps_source": s},
                                                  clock=lambda: 3.0), source)
        game._PIXEL_FPS.update(at=-1e9)
        self.assertIsNone(game.pixel_game_fps(fetch=lambda: {"fps": None, "fps_source": "gamescope_control"},
                                              clock=lambda: 4.0))

    def test_ignores_display_hz_and_missing_pixel(self):
        self.assertIsNone(game.pixel_game_fps(fetch=lambda: {"fps": 60, "fps_source": "display"}, clock=lambda: 1.0))
        game._PIXEL_FPS.update(at=-1e9)

        def down():
            raise OSError("connection refused")
        self.assertIsNone(game.pixel_game_fps(fetch=down, clock=lambda: 2.0))

    def test_cached_between_polls(self):
        calls = []
        fetch = lambda: calls.append(1) or {"fps": 60, "fps_source": "mangohud"}   # noqa: E731
        game.pixel_game_fps(fetch=fetch, clock=lambda: 10.0)
        game.pixel_game_fps(fetch=fetch, clock=lambda: 12.0)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
