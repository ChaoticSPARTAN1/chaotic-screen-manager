# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Canvas, fonts, GIF codec (incl. ffmpeg cross-check), PNG codec, quantizer."""

from __future__ import annotations

import os
import random
import string
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import _util
from chaotic_pixel.gfx import fonts
from chaotic_pixel.gfx.canvas import HEIGHT, WIDTH, Canvas, parse_color
from chaotic_pixel.gfx.gif import GifFrame, decode_gif, encode_gif, lzw_decode, lzw_encode
from chaotic_pixel.gfx.png import decode_png, encode_png
from chaotic_pixel.gfx.quantize import PALETTE_222, quantize


def _noise(seed: int, colors: int = 16) -> Canvas:
    rnd = random.Random(seed)
    pal = [(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(colors)]
    c = Canvas()
    for y in range(HEIGHT):
        for x in range(WIDTH):
            c.pixel(x, y, pal[rnd.randrange(colors)])
    return c


def ffmpeg_accepts(data: bytes, suffix: str = ".gif") -> tuple[bool, str]:
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(data)
        f.flush()
        p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", f.name, "-f", "null", "-"],
                           capture_output=True, text=True, timeout=30)
        return p.returncode == 0 and not p.stderr.strip(), p.stderr


class CanvasTests(unittest.TestCase):
    def test_primitives(self):
        c = Canvas()
        c.rect(1, 1, 3, 2, (255, 0, 0))
        self.assertEqual(c.get(3, 2), (255, 0, 0))
        self.assertEqual(c.get(4, 2), (0, 0, 0))
        c.line(0, 0, 63, 53, (0, 255, 0))
        self.assertEqual(c.get(63, 53), (0, 255, 0))
        c.pixel(-1, 100, (1, 1, 1))  # clipped, no error
        self.assertEqual(c.diff_rect(c.copy()), None)
        d = c.copy()
        d.pixel(10, 20, (9, 9, 9))
        self.assertEqual(d.diff_rect(c), (10, 20, 1, 1))
        self.assertEqual(parse_color("#0f0"), (0, 255, 0))
        with self.assertRaises(ValueError):
            parse_color("nope")

    def test_scale_to_mean(self):
        c = Canvas(fill=(255, 255, 255))
        self.assertTrue(c.scale_to_mean(160))
        self.assertLessEqual(c.mean_channel(), 160)


class FontTests(unittest.TestCase):
    def test_small_covers_printable_ascii(self):
        missing = [ch for ch in string.printable[:95] if not fonts.SMALL.has(ch)]
        self.assertEqual(missing, [])
        for g in fonts.SMALL.glyphs.values():
            self.assertEqual(len(g.rows), 7)
        for g in fonts.TINY.glyphs.values():
            self.assertEqual(len(g.rows), 5)
        for g in fonts.BIG.glyphs.values():
            self.assertEqual(len(g.rows), 14)

    def test_fallbacks_and_elision(self):
        self.assertEqual(fonts.SMALL.glyph("é"), fonts.SMALL.glyph("e"))
        self.assertEqual(fonts.TINY.glyph("a"), fonts.TINY.glyph("A"))
        self.assertEqual(fonts.SMALL.glyph("漢"), fonts.SMALL.glyph("?"))
        s = fonts.SMALL.elide("A very long game title indeed", 40)
        self.assertTrue(s.endswith("…"))
        self.assertLessEqual(fonts.SMALL.measure(s), 40)
        lines = fonts.SMALL.wrap("Starlight Cafe Remix Deluxe Edition", 62, 2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(fonts.SMALL.measure(l) <= 62 for l in lines))


class GifTests(unittest.TestCase):
    def test_lzw_roundtrip(self):
        rnd = random.Random(7)
        for n, bits in ((0, 2), (1, 2), (5000, 4), (20000, 8)):
            data = bytes(rnd.randrange(1 << bits) for _ in range(n))
            self.assertEqual(bytes(lzw_decode(lzw_encode(data, max(2, bits)), max(2, bits))), data)
        # long runs exercise table growth to 4096 and the clear code
        data = bytes([0, 1, 2, 3] * 3000)
        self.assertEqual(bytes(lzw_decode(lzw_encode(data, 2), 2)), data)

    def test_roundtrip_static_and_partial(self):
        a = _noise(1, 12)
        b = a.copy()
        b.rect(20, 10, 5, 4, (255, 255, 255))
        frames, pal = quantize([a, b])
        data = encode_gif([GifFrame(frames[0], 1000), GifFrame(frames[1], 500)], pal)
        dec = decode_gif(data)
        self.assertEqual(len(dec.frames), 2)
        self.assertEqual(dec.frames[0].canvas, a)
        self.assertEqual(dec.frames[1].canvas, b)
        self.assertEqual(dec.frames[1].rect, (20, 10, 5, 4))
        self.assertEqual([f.delay_ms for f in dec.frames], [1000, 500])
        self.assertTrue(dec.loop)

    @unittest.skipUnless(_util.have("ffmpeg"), "ffmpeg missing")
    def test_ffmpeg_accepts_and_decodes_identically(self):
        a = _noise(3, 200)
        frames = [a]
        for i in range(5):
            f = frames[-1].copy()
            f.rect(i * 6, i * 4, 6, 6, (i * 40, 255 - i * 40, 128))
            frames.append(f)
        q, pal = quantize(frames)
        data = encode_gif([GifFrame(f, 100) for f in q], pal)
        ok, err = ffmpeg_accepts(data)
        self.assertTrue(ok, err)
        with tempfile.NamedTemporaryFile(suffix=".gif") as f:
            f.write(data)
            f.flush()
            raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", f.name, "-f", "rawvideo",
                                  "-pix_fmt", "rgb24", "pipe:1"], capture_output=True, timeout=30).stdout
        self.assertEqual(len(raw), len(q) * WIDTH * HEIGHT * 3)
        for i, fr in enumerate(q):
            self.assertEqual(raw[i * 10368 : (i + 1) * 10368], fr.to_bytes(), f"frame {i}")

    def test_upstream_demo_gif_decodes(self):
        mirror = os.environ.get("CHAOTIC_PIXEL_UPSTREAM_REPO")   # a JSAUX-PIXEL checkout (optional)
        demo = Path(mirror) / "examples/demo.gif" if mirror else None
        if demo is None or not demo.exists():
            self.skipTest("set CHAOTIC_PIXEL_UPSTREAM_REPO to a JSAUX-PIXEL checkout")
        dec = decode_gif(demo.read_bytes())
        self.assertGreaterEqual(len(dec.frames), 1)


class PngTests(unittest.TestCase):
    @staticmethod
    def _png(w, h, idat, ctype=2):
        import struct
        import zlib

        def chunk(tag, body):
            return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0))
                + chunk(b"IDAT", idat) + chunk(b"IEND", b""))

    def test_huge_header_refused_before_allocating(self):
        """A 65-byte file claiming 30000x30000 must not allocate a 2.7 GB canvas (unit MemoryMax=256M)."""
        import zlib
        from unittest import mock
        data = self._png(30000, 30000, zlib.compress(b"\0"))
        with mock.patch("chaotic_pixel.gfx.png.Canvas", side_effect=AssertionError("allocated")):
            with self.assertRaisesRegex(ValueError, "too large"):
                decode_png(data)
        with self.assertRaisesRegex(ValueError, "too large"):
            decode_png(self._png(4097, 4096, b""))

    def test_decompression_is_bounded(self):
        """A small IDAT that inflates far beyond the declared size is refused without inflating it all."""
        import zlib
        bomb = zlib.compress(b"\0" * (64 << 20), 9)      # ~64 KB that inflates to 64 MB
        self.assertLess(len(bomb), 1 << 17)
        with self.assertRaisesRegex(ValueError, "larger than its header"):
            decode_png(self._png(64, 54, bomb))
        with self.assertRaisesRegex(ValueError, "truncated"):
            decode_png(self._png(64, 54, zlib.compress(b"\0" * 100)))

    def test_malformed_files_raise_value_error(self):
        import zlib
        good = encode_png(_noise(3))
        cases = [good[:20], good[:40], self._png(4, 4, b"not zlib"), self._png(4, 4, zlib.compress(b"\0" * 52), 5),
                 b"\x89PNG\r\n\x1a\n", b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x05IHDR\x01",
                 self._png(0, 4, b""), self._png(4, 4, zlib.compress(b"\x09" + b"\0" * 51))]
        for i, data in enumerate(cases):
            try:
                decode_png(data)
            except ValueError:
                continue
            except Exception as exc:  # noqa: BLE001
                self.fail(f"case {i}: {type(exc).__name__} instead of ValueError")

    def test_bad_png_is_skipped_by_callers(self):
        import tempfile
        import zlib
        from chaotic_pixel.screens.album import photo_canvas
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / ".chaotic/pixel").mkdir(parents=True)
            (folder / ".chaotic/pixel/abc.png").write_bytes(self._png(30000, 30000, zlib.compress(b"\0")))
            self.assertIsNone(photo_canvas(folder, {"id": "abc"}))
            from chaotic_pixel.core.assets import AssetStore
            from chaotic_pixel.core.spawn import FakeRunner
            store = AssetStore.__new__(AssetStore)
            store.runner = FakeRunner()
            self.assertIsNone(store.thumbnail(str(folder / ".chaotic/pixel/abc.png")))

    def test_roundtrip(self):
        c = _noise(5, 50)
        self.assertEqual(decode_png(encode_png(c)), c)
        big = decode_png(encode_png(c, scale=4))
        self.assertEqual((big.w, big.h), (256, 216))

    @unittest.skipUnless(_util.have("ffmpeg"), "ffmpeg missing")
    def test_decodes_ffmpeg_png_variants(self):
        src = _noise(9, 30)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "in.png").write_bytes(encode_png(src))
            for fmt in ("rgba", "rgb24", "pal8"):
                out = p / f"{fmt}.png"
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(p / "in.png"),
                                "-pix_fmt", fmt, str(out)], check=True, timeout=30)
                # compare with ffmpeg's own decode (pal8 conversion is lossy by design)
                ref = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(out), "-f", "rawvideo",
                                      "-pix_fmt", "rgb24", "pipe:1"], capture_output=True, timeout=30).stdout
                self.assertEqual(decode_png(out.read_bytes()).to_bytes(), ref, fmt)


class QuantizeTests(unittest.TestCase):
    def test_exact_vs_222(self):
        c = _noise(11, 20)
        frames, pal = quantize([c])
        self.assertEqual(len(pal), len(set(pal)))
        self.assertLessEqual(len(pal), 20)
        many = Canvas()
        for y in range(HEIGHT):
            for x in range(WIDTH):
                many.pixel(x, y, (x * 4, y * 4, (x * y) % 256))
        frames, pal = quantize([many])
        self.assertTrue(set(pal) <= set(PALETTE_222))


if __name__ == "__main__":
    unittest.main()
