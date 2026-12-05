# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Hardware controller against the virtual panel: brightness map, guard, dedupe, reconnect."""

from __future__ import annotations

import random
import unittest

from tests import _util  # noqa: F401
from chaotic_pixel.core import hw
from chaotic_pixel.core.hw import Content, HardwareController, apply_power_guard, encode_content, hw_brightness
from chaotic_pixel.devtools.virtual_panel import VirtualPanel
from chaotic_pixel.devtools.fixtures import fixed_context
from chaotic_pixel.gfx.canvas import Canvas, WHITE
from chaotic_pixel.gfx.fonts import SMALL, TINY
from chaotic_pixel.gfx.gif import decode_gif, repaint_variant
from chaotic_pixel.protocol.transport import UsbSerialTransport
from chaotic_pixel.screens.clocks import SystemScreen


class BrightnessTests(unittest.TestCase):
    def test_table(self):
        self.assertEqual(hw_brightness(100, "weak"), 30)
        self.assertEqual(hw_brightness(50, "weak"), 15)
        self.assertEqual(hw_brightness(1, "weak"), 5)
        self.assertEqual(hw_brightness(0, "weak"), 0)
        self.assertEqual(hw_brightness(100, "strong"), 80)
        self.assertEqual(hw_brightness(1, "strong"), 5)

    def test_full_range_maps_every_slider_position_on_either_port(self):
        for supply in ("weak", "strong"):
            for percent in range(101):
                self.assertEqual(hw_brightness(percent, supply, "full"), percent)
                self.assertEqual(hw.guarded_brightness_frame(percent), hw.dy_frame.build_brightness(percent))

    def test_fuzz_never_above_ceiling(self):
        rnd = random.Random(1)
        for _ in range(5000):
            supply = rnd.choice(["weak", "strong", "auto", "bogus"])
            v = hw_brightness(rnd.randint(-500, 500), supply)
            self.assertLessEqual(v, hw.CAP.get(supply, hw.CAP["weak"]))
            hw.guarded_brightness_frame(v)
        with self.assertRaises(ValueError):
            hw.guarded_brightness_frame(101)


class GuardTests(unittest.TestCase):
    def test_uploaded_system_monitor_labels_are_white(self):
        screen = SystemScreen()
        for source, rate_label in (("display", "HZ"), ("game", "FPS")):
            with self.subTest(source=source):
                ctx = fixed_context(screen)
                ctx.data = {**ctx.data, "fps": {"fps": 60, "fps_source": source}}
                frame = decode_gif(encode_content(screen.render(ctx)).gif).frames[0].canvas
                labels = Canvas()
                labels.text(TINY, 63 - SMALL.measure("000") - 2, 3, rate_label, WHITE, align="right")
                for y, label in ((12, "GPU"), (26, "CPU"), (40, "RAM")):
                    labels.text(TINY, 1, y, label, WHITE)
                for y in range(labels.h):
                    for x in range(labels.w):
                        if labels.get(x, y) == WHITE:
                            self.assertEqual(frame.get(x, y), WHITE, (x, y))

    def test_dashboard_stills_match_the_panel_trials(self):
        screen = SystemScreen()
        ctx = fixed_context(screen)
        ctx.data = dict(ctx.data)
        for gpu, cpu in ((7, 4), (11, 8)):
            ctx.data.update(perf={"cpu": cpu, "gpu": gpu, "ram": 38},
                            fps={"fps": 60, "fps_source": "display"})
            content = screen.render(ctx)
            gif = encode_content(content).gif
            pos = 13 + 3 * (2 << (gif[10] & 7))
            self.assertEqual(gif[pos], 0x2C)
            width = gif[pos + 10] + 1
            self.assertEqual(width, 4)
            pos += 11
            packed = bytearray()
            while gif[pos]:
                n = gif[pos]
                packed.extend(gif[pos + 1:pos + 1 + n])
                pos += n + 1
            codes = [code for byte in packed for code in (byte & 15, byte >> 4)]
            end = codes.index(9)
            self.assertEqual(codes[:end].count(8), 54 * 11)
            self.assertEqual(sum(code < 8 for code in codes[:end]), 64 * 54)
            self.assertLessEqual(max(codes[:end]), 8)
            alt = repaint_variant(gif)
            self.assertNotEqual(alt, gif)
            self.assertEqual(len(alt), len(gif))
            for data in (gif, alt):
                self.assertEqual(decode_gif(data).frames[0].canvas, content.frames[0])

    def test_small_budget_system_frames_use_fixed_width_codes_and_preserve_pixels(self):
        screen = SystemScreen()
        ctx = fixed_context(screen)
        ctx.data = dict(ctx.data)
        for gpu, fps in [(9, 20), (11, 20), (0, 19), (100, 120)]:
            with self.subTest(gpu=gpu, fps=fps):
                ctx.data.update(perf={"cpu": 3, "gpu": gpu, "ram": 35},
                                fps={"fps": fps, "fps_source": "game"})
                content = screen.render(ctx)
                report = encode_content(content, 1024)
                self.assertTrue(report.changes)
                self.assertLessEqual(report.bytes, 1024)
                gif = report.gif
                self.assertEqual(decode_gif(gif).frames[0].canvas, content.frames[0])
                palette_end = 13 + 3 * (2 << (gif[10] & 7))
                code_start = palette_end + 8 + 10  # graphic control + image descriptor
                self.assertEqual(gif[code_start], 8)
                packed = bytearray()
                i = code_start + 1
                while gif[i]:
                    n = gif[i]
                    packed.extend(gif[i + 1:i + 1 + n])
                    i += 1 + n
                bits = int.from_bytes(packed, "little")
                codes = [(bits >> offset) & 511 for offset in range(0, len(packed) * 8 - 8, 9)]
                self.assertEqual((codes[0], codes[-1]), (256, 257))
                self.assertGreater(codes.count(256), 1)

    def test_bright_animation_capped(self):
        frames = [Canvas(fill=(255, 255, 255)), Canvas(fill=(250, 250, 250))]
        out, changes = apply_power_guard(Content(frames, [40, 40]), "strong", 160)
        self.assertEqual(out.delays_ms, [125, 125])
        out, _ = apply_power_guard(Content(frames, [40, 40]), "weak", 160)
        self.assertEqual(out.delays_ms, [250, 250])
        dark = [Canvas(fill=(10, 10, 10)), Canvas(fill=(20, 20, 20))]
        out, changes = apply_power_guard(Content(dark, [40, 40]), "strong", 160)
        self.assertEqual(out.delays_ms, [40, 40])
        self.assertEqual(changes, [])

    def test_static_dimmed(self):
        out, changes = apply_power_guard(Content.still(Canvas(fill=(255, 255, 255))), "weak", 160)
        self.assertLessEqual(out.frames[0].mean_channel(), 160)
        self.assertTrue(changes)

    def test_budget_reduces_frames(self):
        rnd = random.Random(2)
        frames = []
        for _ in range(40):
            c = Canvas()
            for y in range(54):
                for x in range(64):
                    c.pixel(x, y, (rnd.randrange(0, 256, 85), rnd.randrange(0, 256, 85), rnd.randrange(0, 256, 85)))
            frames.append(c)
        rep = encode_content(Content(frames, [100] * 40), limit=32768)
        self.assertLessEqual(rep.bytes, 32768)
        self.assertLess(rep.frames, 40)
        self.assertTrue(rep.changes)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.vp = VirtualPanel()
        self.settings = {"min_upload_interval_ms": 250, "safety": {"max_mean_static": 160, "max_gif_bytes": 32768}}
        self.connects = 0

        def connector():
            self.connects += 1
            t = UsbSerialTransport(port=self.vp.slave_path, inter_packet_delay_s=0.0, reply_timeout_s=0.2,
                                   packet_retries=2)
            return t, {"device": self.vp.slave_path, "supply": "weak", "bus_port": "1-4"}

        self.hw = HardwareController(connector, lambda: self.settings, retry_disconnected_s=0.05)
        self.hw.start()

    def tearDown(self):
        self.hw.stop(blank=True)
        self.vp.close()

    def _img(self, color):
        c = Canvas()
        c.rect(10, 10, 20, 20, color)
        return c

    def test_connect_upload_dedupe_and_blank_on_stop(self):
        self.assertTrue(self.vp.wait_for(lambda s: s.power is True and s.brightness == 30, 5))
        self.hw.show(Content.still(self._img((200, 0, 0)), "red"))
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) == 1, 5))
        self.assertEqual(self.vp.last_image, self._img((200, 0, 0)))
        self.hw.show(Content.still(self._img((200, 0, 0)), "red again"))
        import time
        time.sleep(0.6)
        self.assertEqual(len(self.vp.state.gifs), 1, "identical content must not be re-uploaded")
        self.assertGreaterEqual(self.hw.state.skipped_duplicates, 1)
        self.hw.set_brightness(50)
        self.assertTrue(self.vp.wait_for(lambda s: s.brightness == 15, 3))
        self.hw.stop(blank=True)
        self.assertTrue(self.vp.wait_for(lambda s: s.power is False, 3))
        self.assertEqual(self.vp.state.session_errors, [])

    def test_reconnect_restores_power_brightness_frame(self):
        self.hw.set_brightness_range("full")
        self.assertTrue(self.vp.wait_for(lambda s: s.power is True and s.brightness == 100, 5))
        self.hw.show(Content.still(self._img((0, 200, 0)), "green"))
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) == 1, 5))
        # unplug: every reply dropped -> transport error -> disconnected
        self.vp.faults.drop_replies = 10
        self.hw.set_power(True)
        self.assertTrue(self.vp.wait_for(lambda s: self.vp.faults.drop_replies == 0, 10))
        before = len(self.vp.state.commands)
        self.vp.state.power = None
        self.vp.state.brightness = None
        self.assertTrue(self.vp.wait_for(lambda s: s.power is True and s.brightness == 100, 10))
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) >= 2, 10))
        self.assertGreaterEqual(self.vp.state.begins_skipped, 1)
        self.assertNotEqual(self.vp.state.gifs[0], self.vp.state.gifs[-1])
        self.assertEqual(self.vp.state.decoded[0].frames[0].canvas,
                         self.vp.state.decoded[-1].frames[0].canvas)
        self.assertGreater(len(self.vp.state.commands), before)
        self.assertGreaterEqual(self.connects, 2)

    def test_refresh_survives_a_newer_reading_and_subsequent_dedupe(self):
        content = Content.still(self._img((0, 80, 0)), "system")
        self.hw.show(content)
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) == 1, 5))
        for count in (2, 3):
            # Hold the worker while a regular reading replaces the pending repaint.
            with self.hw._cv:
                self.hw.show(content, force=True)
                self.hw.show(content)
            self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) == count, 5))
            self.assertEqual(self.vp.state.decoded[-1].frames[0].canvas, content.frames[0])
        self.assertEqual(self.vp.state.gifs[0], self.vp.state.gifs[2])
        import time
        self.hw.show(content)
        deadline = time.monotonic() + 5
        while self.hw.state.skipped_duplicates == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.hw.state.skipped_duplicates, 1)
        self.assertEqual(len(self.vp.state.gifs), 3)

    def test_unplug_is_logged_and_recovers(self):
        """The owner's replug test (2026-11-15): link lost -> logged -> reconnected -> logged."""
        self.assertTrue(self.vp.wait_for(lambda s: s.power is True, 5))
        self.hw.show(Content.still(self._img((0, 120, 0)), "g"))
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) == 1, 5))
        with self.assertLogs("chaotic_pixel.hw", level="INFO") as logs:
            self.vp.faults.drop_replies = 10             # the panel stops answering: unplugged
            self.hw.show(Content.still(self._img((0, 0, 120)), "b"))
            self.assertTrue(self.vp.wait_for(lambda s: self.vp.faults.drop_replies == 0, 10))
            self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) >= 2, 10), "recovers and shows the new frame")
        text = "\n".join(logs.output)
        self.assertIn("panel link lost", text)
        self.assertIn("connected to", text)

    def test_fast_replug_while_idle_is_caught_by_usb_identity(self):
        import time
        ids = iter(["1:4", "1:4", "1:6", "1:6", "1:6", "1:6"])
        vp = VirtualPanel()

        def connector():
            t = UsbSerialTransport(port=vp.slave_path, inter_packet_delay_s=0.0, reply_timeout_s=0.2, packet_retries=2)
            return t, {"device": vp.slave_path, "supply": "weak", "bus_port": "1-4"}

        h = HardwareController(connector, lambda: self.settings, retry_disconnected_s=0.05, check_connected_s=0.1,
                               identify=lambda _p: next(ids, "1:6"))
        with self.assertLogs("chaotic_pixel.hw", level="INFO") as logs:
            h.start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not any("re-plugged" in m for m in logs.output):
                time.sleep(0.05)
            while time.monotonic() < deadline and sum("connected to" in m for m in logs.output) < 2:
                time.sleep(0.05)
        h.stop(blank=False)
        vp.close()
        text = "\n".join(logs.output)
        self.assertIn("re-plugged (usb 1:4 -> 1:6)", text)
        self.assertGreaterEqual(text.count("connected to"), 2, "reconnects to the new device")

    def test_usb_identity_is_none_for_a_pty(self):
        from chaotic_pixel.core.hw import usb_identity
        self.assertIsNone(usb_identity(self.vp.slave_path))
        self.assertIsNone(usb_identity(None))

    def test_on_connected_fires_after_restore(self):
        import time
        vp = VirtualPanel()
        seen = []

        def connector():
            t = UsbSerialTransport(port=vp.slave_path, inter_packet_delay_s=0.0, reply_timeout_s=0.2, packet_retries=2)
            return t, {"device": vp.slave_path, "supply": "weak", "bus_port": "1-4"}

        hw2 = HardwareController(connector, lambda: self.settings, retry_disconnected_s=0.05)
        hw2.on_connected.append(lambda: seen.append(vp.state.power))
        hw2.start()
        try:
            deadline = time.monotonic() + 5
            while not seen and time.monotonic() < deadline:
                time.sleep(0.05)
            # brightness is unacknowledged (firmware never replies), so only POWER is observable here
            self.assertEqual(seen[:1], [True], "fires after the restore sequence (power acknowledged)")
        finally:
            hw2.stop(blank=False)
            vp.close()

    def test_injected_faults_recover(self):
        self.assertTrue(self.vp.wait_for(lambda s: s.power is True, 5))
        self.vp.faults.corrupt_replies = 1
        self.vp.faults.reject_chunk = 1
        self.hw.show(Content.still(self._img((0, 0, 200)), "blue"))
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) == 1, 10))
        self.assertEqual(self.vp.last_image, self._img((0, 0, 200)))

    def test_shadow_mode_when_connector_refuses(self):
        def refuse():
            raise PermissionError("owner is stock")

        h = HardwareController(refuse, lambda: self.settings, retry_disconnected_s=0.05)
        h.start()
        rep = h.show(Content.still(self._img((9, 9, 9))))
        import time
        time.sleep(0.2)
        self.assertTrue(h.state.shadow)
        self.assertIn("owner is stock", h.state.shadow_reason)
        self.assertIsNotNone(h.current)
        self.assertGreater(rep.bytes, 0)
        h.stop()


if __name__ == "__main__":
    unittest.main()


class SplashTests(unittest.TestCase):
    def test_splash_is_legible_and_non_overlapping(self):
        from chaotic_pixel.screens.content import splash_content
        c = splash_content().frames[0]
        rows = [y for y in range(c.h) if any(c.get(x, y) != (0, 0, 0) for x in range(c.w))]
        bands, start = [], rows[0]
        for a, b in zip(rows, rows[1:]):
            if b != a + 1:
                bands.append((start, a)); start = b
        bands.append((start, rows[-1]))
        self.assertEqual(len(bands), 3, f"wordmark, rule, subtitle as separate bands: {bands}")
        for (_, end), (nxt, _) in zip(bands, bands[1:]):
            self.assertGreaterEqual(nxt - end - 1, 4, "at least 4 px between bands")
        cols = [x for x in range(c.w) if any(c.get(x, y) != (0, 0, 0) for y in range(c.h))]
        self.assertGreaterEqual(cols[0], 2); self.assertLessEqual(cols[-1], c.w - 3)
