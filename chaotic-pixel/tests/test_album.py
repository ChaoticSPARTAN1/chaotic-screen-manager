# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The Pixel photo album screen: same photo as the E-Ink, crossfade then hold, safe names."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests import _util
from chaotic_pixel.core.hw import encode_content
from chaotic_pixel.gfx.canvas import Canvas
from chaotic_pixel.gfx.png import encode_png
from chaotic_pixel.screens import album as album_screen
from chaotic_pixel.screens.base import RenderContext

EINK_SRC = _util.ROOT.parent / "chaotic-eink"


def make_album(root: Path, name: str, colors, **settings) -> Path:
    d = root / name
    (d / ".chaotic/pixel").mkdir(parents=True)
    photos = []
    for i, color in enumerate(colors):
        pid = f"{i:012x}"
        c = Canvas(fill=color)
        c.rect(10 + i, 10, 20, 20, (255, 255, 255))
        (d / ".chaotic/pixel" / f"{pid}.png").write_bytes(encode_png(c))
        photos.append({"id": pid, "file": f"p{i}.jpg", "hidden": False})
    data = {"name": name, "settings": {"interval_sec": 300, "order": "sequence", "caption": "none", **settings},
            "photos": photos, "cover": photos[0]["id"] if photos else None}
    (d / "album.json").write_text(json.dumps(data))
    return d


class AlbumScreenTests(unittest.TestCase):
    def setUp(self):
        self.root = _util.mkdtemp(self)
        patcher = mock.patch.dict(os.environ, {"CHAOTIC_ALBUMS_DIR": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.screen = album_screen.AlbumScreen()

    def ctx(self, now, **params):
        return RenderContext(now=now, settings={}, params=params, data={})

    def test_album_option_is_a_choice_of_existing_albums(self):
        make_album(self.root, "Trip", [(1, 2, 3)])
        make_album(self.root, "Beach", [(1, 2, 3)])
        (self.root / "not-an-album").mkdir()
        enum = self.screen.describe()["params_schema"]["properties"]["album"]["enum"]
        self.assertEqual(enum, ["", "Beach", "Trip"])

    def test_no_albums_is_a_message(self):
        content = self.screen.render(self.ctx(1_000_000))
        self.assertEqual(len(content.frames), 1)
        self.assertTrue(content.frames[0].mean_channel() > 0)

    def test_crossfade_then_hold_then_still(self):
        make_album(self.root, "Trip", [(200, 0, 0), (0, 0, 200), (0, 200, 0)])
        slot = 1_000_200                       # a multiple of 300
        start = self.screen.render(self.ctx(slot + 5, album="Trip"))
        self.assertEqual(len(start.frames), album_screen.FADE_STEPS + 1)
        self.assertFalse(start.loop)
        self.assertGreater(start.delays_ms[-1], 290_000, "hold outlasts the rest of the slot")
        self.assertLessEqual(start.delays_ms[-1], 655_000, "GIF delay limit")
        report = encode_content(start)
        self.assertLessEqual(report.bytes, 32768)
        self.assertEqual(report.frames, album_screen.FADE_STEPS + 1, report.changes)
        # the scheduler re-renders when the photo changes, never in between
        k1 = self.screen.tick_key(self.ctx(slot + 5, album="Trip"))
        self.assertEqual(k1, self.screen.tick_key(self.ctx(slot + 299, album="Trip")))
        self.assertNotEqual(k1, self.screen.tick_key(self.ctx(slot + 300, album="Trip")))

    def test_long_interval_resends_a_still(self):
        make_album(self.root, "Slow", [(200, 0, 0), (0, 0, 200)], interval_sec=3600)
        slot = 3600 * 300
        first = self.screen.render(self.ctx(slot + 1, album="Slow"))
        self.assertLessEqual(first.delays_ms[-1], 655_000)
        k1 = self.screen.tick_key(self.ctx(slot + 1, album="Slow"))
        k2 = self.screen.tick_key(self.ctx(slot + 601, album="Slow"))
        self.assertNotEqual(k1, k2, "re-sent before the GIF hold runs out")
        self.assertEqual(len(self.screen.render(self.ctx(slot + 601, album="Slow")).frames), 1)

    def test_hidden_empty_and_bad_names(self):
        d = make_album(self.root, "Hidden", [(1, 2, 3)])
        data = json.loads((d / "album.json").read_text())
        data["photos"][0]["hidden"] = True
        (d / "album.json").write_text(json.dumps(data))
        self.assertEqual(len(self.screen.render(self.ctx(10_000, album="Hidden")).frames), 1)
        for bad in ("../x", ".chaotic", "a/b"):
            self.assertIsNone(album_screen.load_album(bad))
        data["photos"][0].update(hidden=False, id="../../etc")
        (d / "album.json").write_text(json.dumps(data))
        self.assertEqual(len(self.screen.render(self.ctx(10_000, album="Hidden")).frames), 1)

    @unittest.skipUnless((EINK_SRC / "chaotic_eink/albums.py").exists(), "E-Ink package not alongside")
    def test_same_photo_as_the_eink(self):
        sys.path.insert(0, str(EINK_SRC))
        self.addCleanup(sys.path.remove, str(EINK_SRC))
        from chaotic_eink import albums as eink_albums
        for order in ("sequence", "shuffle"):
            data = {"name": "Mix", "settings": {"interval_sec": 120, "order": order},
                    "photos": [{"id": f"{i:012x}", "hidden": i == 3} for i in range(7)]}
            for now in range(1_700_000_000, 1_700_000_000 + 86400 * 3, 7919):
                with self.subTest(order=order, now=now):
                    self.assertEqual(album_screen.pick(data, now)[0]["id"], eink_albums.pick(data, now)[0]["id"])


if __name__ == "__main__":
    unittest.main()
