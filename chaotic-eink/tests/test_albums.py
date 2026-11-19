# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Photo albums: auto-tune choices, Pixel thumbnails, storage safety.  Synthetic images only."""
from __future__ import annotations

import json
import unittest

from ._support import ScratchHome, needs_site


def _sensor_noise(img, sigma=6):
    """Real photos carry sensor/JPEG noise; flat synthetic fills would count as graphics."""
    from PIL import Image, ImageChops
    noise = Image.effect_noise(img.size, sigma)
    return ImageChops.add(img, Image.merge("RGB", [noise] * 3), scale=1.0, offset=-128)


def _photo(kind: str):
    from PIL import Image, ImageDraw, ImageFilter
    if kind == "dim":            # a low-light photo: everything between 30 and 95
        img = Image.new("RGB", (900, 1200), (38, 34, 40))
        d = ImageDraw.Draw(img)
        d.ellipse((260, 240, 640, 700), fill=(92, 74, 66))
        d.rectangle((180, 720, 720, 1200), fill=(60, 58, 80))
        return _sensor_noise(img.filter(ImageFilter.GaussianBlur(3)))
    if kind == "bright":         # high key: nothing darker than ~160
        img = Image.new("RGB", (1500, 1000), (235, 240, 245))
        d = ImageDraw.Draw(img)
        d.rectangle((0, 520, 1500, 1000), fill=(240, 225, 190))
        d.rectangle((0, 400, 1500, 520), fill=(120, 190, 220))
        return _sensor_noise(img.filter(ImageFilter.GaussianBlur(2)))
    if kind == "snow":           # nearly all white, a few dark trees: still a photo
        img = Image.new("RGB", (1200, 800), (244, 246, 250))
        d = ImageDraw.Draw(img)
        for x in range(100, 1200, 260):
            d.polygon([(x, 700), (x + 40, 560), (x + 80, 700)], fill=(30, 50, 35))
        return _sensor_noise(img, 4)
    img = Image.new("RGB", (800, 400), "white")     # a logo: two colours
    ImageDraw.Draw(img).rectangle((100, 100, 700, 300), fill="black")
    return img


@needs_site
class AutoTune(unittest.TestCase):
    def test_dim_photo_is_dithered_and_lifted_not_posterized(self):
        from chaotic_eink import albums
        a = albums.auto_tune(_photo("dim"))
        self.assertNotEqual(a["dither"], "threshold", "a camera photo is always dithered")
        self.assertGreater(a["gamma"], 1.0, "dark mid-tones are lifted")
        self.assertLessEqual(a["gamma"], albums.GAMMA_LIFT_MAX, "but not bleached")
        self.assertGreater(a["shadows"], 0, "dark photos get a shadow lift")
        self.assertGreaterEqual(a["white"], albums.WHITE_FLOOR, "faces are not blown out")
        self.assertGreaterEqual(a["white"] - a["black"], albums.MIN_SPAN, "stretch limited (no noise blow-up)")

    def test_high_key_photo_keeps_its_mid_tones(self):
        from chaotic_eink import albums
        a = albums.auto_tune(_photo("bright"))
        self.assertLessEqual(a["black"], 60, "the sea must not turn solid black")
        self.assertNotEqual(a["dither"], "threshold")
        self.assertNotEqual(albums.auto_tune(_photo("snow"))["dither"], "threshold", "snow is not a document")

    def test_graphics_skip_dithering(self):
        from chaotic_eink import albums
        self.assertEqual(albums.auto_tune(_photo("logo"))["dither"], "threshold")


@needs_site
class Storage(unittest.TestCase):
    def test_dither_is_reproducible_and_pixel_never_gets_white_bars(self):
        from PIL import Image
        from chaotic_eink import albums
        gray = Image.new("L", (64, 40), 150)
        a = albums.dither(gray, albums.clean({**albums.DEFAULTS}))
        self.assertEqual(a.tobytes(), albums.dither(gray, albums.clean({**albums.DEFAULTS})).tobytes())
        px = albums.pixel_image(Image.new("RGB", (900, 1200), (200, 30, 30)),
                                albums.clean({**albums.DEFAULTS, "fit": "contain", "pad": "white"}))
        self.assertLess(sum(px.getpixel((0, 27))), 300, "white pad becomes a dark backdrop on the LEDs")


    def test_retune_rewrites_the_pixel_thumbnail_and_names_are_safe(self):
        from chaotic_eink import albums
        with ScratchHome() as home:
            src = home.path("in")
            src.mkdir()
            _photo("dim").save(src / "dim.jpg", quality=90)
            albums.create("Family / Trip")
            self.assertEqual(albums.album_dir("Family / Trip").name, "Family Trip")
            for bad in ("..", "", "///", ". ."):
                with self.subTest(bad=bad), self.assertRaises(albums.AlbumError):
                    albums.album_dir(bad)
            for tricky, safe in (("../x", "x"), (".hidden", "hidden"), ("a/../../b", "a....b")):
                with self.subTest(tricky=tricky):
                    d = albums.album_dir(tricky)
                    self.assertEqual((d.name, d.parent), (safe, albums.root()))
            pid = albums.add_photos("Family / Trip", [str(src)])["added"][0]["id"]
            thumb = albums.album_dir("Family Trip") / ".chaotic/pixel" / f"{pid}.png"
            thumb.write_bytes(b"stale")
            albums.retune("Family Trip", pid)
            from PIL import Image
            with Image.open(thumb) as im:
                self.assertEqual(im.size, (albums.PIXEL_W, albums.PIXEL_H))
            meta = json.loads((albums.album_dir("Family Trip") / "album.json").read_text())
            self.assertEqual(meta["photos"][0]["adjust"], {})
            self.assertTrue(str(albums.album_dir("x")).startswith(str(home.path("Pictures"))),
                            "albums live in Pictures, never in the code folder")

    def test_reprocess_from_originals_keeps_manual_values_and_framing_is_per_shape(self):
        from PIL import Image
        from chaotic_eink import albums
        with ScratchHome() as home:
            src = home.path("in")
            src.mkdir()
            _photo("dim").save(src / "tall.jpg", quality=90)          # 900x1200 portrait
            _photo("bright").save(src / "wide.jpg", quality=90)       # 1500x1000 landscape
            albums.create("A")
            added = albums.add_photos("A", [str(src)])["added"]
            ids = {a["file"]: a["id"] for a in added}
            original = (albums.album_dir("A") / "tall.jpg").read_bytes()
            data = albums.load("A")
            tall = albums.find(data, ids["tall.jpg"])
            self.assertEqual(tall["auto_v"], albums.AUTO_VERSION)
            f = albums.frame_for(tall, albums.effective(tall), 648, 438)
            self.assertTrue(f["auto"])
            self.assertEqual((f["zoom"], f["focus_y"]), (1.0, albums.PORTRAIT_FOCUS_Y),
                             "tall photos fill the screen, cropped in their upper-middle")
            wide = albums.find(data, ids["wide.jpg"])
            self.assertEqual(albums.frame_for(wide, albums.effective(wide), 648, 438)["zoom"], 1.0)
            # hand framing + a trim; zoomed out renders the full box with a backdrop
            albums.update_photo("A", ids["tall.jpg"], adjust={"focus_x": 0.5, "focus_y": 0.4, "zoom": 0.6,
                                                              "trim_t": 0.1, "contrast": 15, "pad": "white"})
            photo = albums.find(albums.load("A"), ids["tall.jpg"])
            frame = albums.render_eink("A", photo)
            self.assertEqual(frame.size, (albums.EINK_W, albums.EINK_H))
            self.assertEqual(frame.getpixel((2, albums.STATUS_H + 200)), (255, 255, 255), "white backdrop")
            self.assertFalse(albums.frame_for(photo, albums.effective(photo), 648, 438)["auto"])
            # reprocess everything from the originals: manual values survive, originals untouched
            r = albums.retune_all("A")
            self.assertEqual(len(r["retuned"]), 2)
            photo = albums.find(albums.load("A"), ids["tall.jpg"])
            self.assertEqual(photo["adjust"]["contrast"], 15)
            self.assertEqual((albums.album_dir("A") / "tall.jpg").read_bytes(), original)
            # back to auto framing, other manual values stay
            photo = albums.update_photo("A", ids["tall.jpg"], clear=list(albums.FRAME_KEYS))
            self.assertNotIn("zoom", photo["adjust"])
            self.assertEqual(photo["adjust"]["contrast"], 15)
            # whole-photo fit on the Pixel shape
            px = albums.pixel_image(Image.new("RGB", (900, 1200), (200, 30, 30)),
                                    albums.clean({**albums.DEFAULTS, "fit": "contain", "pad": "black"}))
            self.assertEqual(px.getpixel((0, 27)), (0, 0, 0))

    def test_pixel_thumbnail_keeps_dark_areas_neutral(self):
        """Levels act on brightness: a near-black grey background must not pick up a colour cast."""
        from PIL import Image
        from chaotic_eink import albums
        img = Image.new("RGB", (640, 540), (38, 36, 38))
        px = albums.pixel_image(img, albums.clean({**albums.DEFAULTS, "black": 30, "white": 140, "gamma": 2.0}))
        r, g, b = px.getpixel((10, 10))
        self.assertGreater(r + g + b, 3 * 38, "brightened")
        self.assertLessEqual(max(r, g, b) - min(r, g, b), 12, (r, g, b))

    def test_untrusted_album_data_is_contained(self):
        """album.json from disk, captions, review notes and huge images cannot escape or exhaust."""
        from chaotic_eink import albums
        from unittest import mock
        with ScratchHome() as home:
            src = home.path("in")
            src.mkdir()
            _photo("dim").save(src / "a.jpg", quality=90)
            albums.create("A")
            pid = albums.add_photos("A", [str(src)], captions={"a.jpg": "x" * 5000})["added"][0]["id"]
            self.assertEqual(len(albums.find(albums.load("A"), pid)["caption"]), 120)
            albums.update_photo("A", pid, reviewed="<img src=x onerror=alert(1)>")
            self.assertNotIn("<", albums.find(albums.load("A"), pid)["reviewed"])
            meta = albums.album_dir("A") / "album.json"
            data = json.loads(meta.read_text())
            for bad in ("../../.bashrc", "/etc/passwd", ".hidden.jpg", None):
                data["photos"].append({**data["photos"][0], "id": "x", "file": bad})
            meta.write_text(json.dumps(data))
            self.assertEqual([p["file"] for p in albums.load("A")["photos"]], ["a.jpg"])
            with mock.patch.object(albums, "MAX_PIXELS", 1000), self.assertRaises(albums.AlbumError):
                albums._open(src / "a.jpg")
            with mock.patch.object(albums, "MAX_ADD_SCAN", 1), self.assertRaises(albums.AlbumError):
                albums.add_photos("A", [str(home.path("."))])


if __name__ == "__main__":
    unittest.main()


class AlbumWindow(unittest.TestCase):
    def test_gaming_mode_opens_fullscreen(self):
        import contextlib
        import io
        import shutil
        from unittest import mock
        from chaotic_eink import launcher
        if not shutil.which("qml6"):
            self.skipTest("qml6 not installed")
        # gamescope only: the desktop Steam client also sets SteamGameId for what it starts
        for env, want in (({"XDG_CURRENT_DESKTOP": "gamescope"}, True), ({"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}, True),
                          ({"SteamGameId": "123", "XDG_CURRENT_DESKTOP": "KDE"}, False),
                          ({"XDG_CURRENT_DESKTOP": "KDE"}, False)):
            with self.subTest(env=env), mock.patch.dict("os.environ", env, clear=False):
                for k in ("SteamGameId", "GAMESCOPE_WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"):
                    if k not in env:
                        os_env = __import__("os").environ
                        os_env.pop(k, None)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    launcher.open_albums_window(["--print"])
                self.assertEqual("--fullscreen" in out.getvalue(), want, out.getvalue())
