# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Clock, Dashboard ("Game Session") and System Monitor screens.

Layouts are original. Stock parity is checked against the V1.3 frame capture in the
LIVE parity pass; until then they are labelled "not yet compared".
"""

from __future__ import annotations

from ..gfx import icons
from ..gfx.canvas import Canvas, WHITE
from ..gfx.fonts import BIG, SMALL, TINY
from . import widgets as w
from .base import RenderContext, Screen


def _metrics(ctx: RenderContext, damp: dict | None = None) -> dict:
    p = ctx.get("perf")
    f = ctx.get("fps")
    m = {"cpu": p.get("cpu"), "gpu": p.get("gpu"), "ram": p.get("ram"), "fps": f.get("fps"),
         "fps_source": f.get("fps_source")}
    return m if damp is None else {**m, **damp}


def _ikey(v):
    return None if v is None else int(round(v))


class ClockScreen(Screen):
    id = "clock"
    name = "Clock"
    description = "Date, large HH:MM with blinking colon, weather icon and a seconds rail (stock 'productivity')"
    needs = ("weather",)
    badge_slot = (45, 1, 8, 5)
    minute_animation = True
    parity = True
    stock_module = "productivity"

    def tick_key(self, ctx):
        t = ctx.local()
        cur = ctx.get("weather").get("current") or {}
        return (t.strftime("%Y%m%d%H%M"), ctx.settings.get("time_format"), cur.get("kind"))

    def render_base(self, ctx):
        c = Canvas()
        t = ctx.local()
        c.text(TINY, 1, 1, w.date_line(t), w.DIM)
        kind = (ctx.get("weather").get("current") or {}).get("kind", "unknown")
        icons.draw_weather(c, kind, 56, 1)
        text, ampm = w.hhmm(t, ctx.settings.get("time_format", "12h"))
        w.big_time(c, text, 32, 14, colon_on=True)
        if ampm:
            c.text(TINY, 62, 32, ampm, w.DIM, align="right")
        return c

    def draw_second(self, c, ctx, second):
        if second % 2:   # blink: clear the colon column on odd seconds
            text, _ = w.hhmm(ctx.local(), ctx.settings.get("time_format", "12h"))
            x = 32 - BIG.measure(text) // 2 + BIG.measure(text[: text.index(":")]) + BIG.spacing
            c.rect(x, 14, BIG.glyph(":").width, 14, (0, 0, 0))
        w.seconds_rail(c, 48, second)
        w.seconds_rail(c, 49, second)
        return c


class DashboardScreen(Screen):
    id = "dashboard"
    name = "Game Session"
    description = "Time, weather, CPU/GPU/RAM bars, FPS and a seconds rail (stock 'dashboard')"
    needs = ("perf", "fps", "weather")
    # Row 1: date | agent badge | "FPS 144" (label + number together, top right)
    # Row 2: time AM | weather icon + temperature (the slot the FPS number used to have)
    # Date <= 24 px wide, FPS block <= 24 px: the badge sits between them with its 1 px clear ring.
    badge_slot = (28, 1, 8, 5)
    minute_animation = True
    parity = True
    stock_module = "dashboard"
    metric_keys = ("cpu", "gpu", "ram")

    def tick_key(self, ctx):
        t = ctx.local()
        m = {**_metrics(ctx), **(ctx.extra.get("damped") or {})}
        cur = ctx.get("weather").get("current") or {}
        return (t.strftime("%Y%m%d%H%M"), ctx.settings.get("time_format"), cur.get("kind"),
                _ikey(cur.get("temp_c")), ctx.settings.get("temperature_unit"), m.get("fps_source") == "display",
                _ikey(m["cpu"]), _ikey(m["gpu"]), _ikey(m["ram"]), _ikey(m["fps"]))

    # gap rules (nothing cluttered): 3 px between "FPS" and its number, 2 px between the
    # weather icon and its temperature, at least 3 px between the time and the weather block
    LABEL_GAP = 2
    FPS_GAP = 3
    TIME_GAP = 3

    @classmethod
    def weather_block(cls, time_end: int, temp: str) -> tuple:
        """Right-aligned weather on the time row: (icon_x or None, text_x, font, text_y).

        The temperature keeps the clock's font
        whenever possible.  Order: icon + temperature; temperature alone (a 3-digit or
        negative reading next to a 2-digit hour); icon + small temperature; icon only."""
        start = time_end + cls.TIME_GAP
        width = SMALL.measure(temp)
        if 64 - (7 + cls.LABEL_GAP + width) >= start:
            x = 64 - (7 + cls.LABEL_GAP + width)
            return x, x + 7 + cls.LABEL_GAP, SMALL, 9
        if 64 - width >= start:
            return None, 64 - width, SMALL, 9
        tiny = TINY.measure(temp)
        if 64 - (7 + cls.LABEL_GAP + tiny) >= start:
            x = 64 - (7 + cls.LABEL_GAP + tiny)
            return x, x + 7 + cls.LABEL_GAP, TINY, 11
        return 57, None, None, None

    def render_base(self, ctx):
        c = Canvas()
        t = ctx.local()
        m = {**_metrics(ctx), **(ctx.extra.get("damped") or {})}
        # row 1: date ........ [badge] ........ FPS 58
        c.text(TINY, 1, 1, w.date_line(t, weekday=False), w.DIM)
        fps = m.get("fps")
        fps_t = "--" if fps is None else str(min(int(fps), 999))      # 3 digits fit next to the badge
        c.text(TINY, 63, 1, fps_t, w.GOOD if fps is not None else w.DIM, align="right")
        label = "HZ" if m.get("fps_source") == "display" else "FPS"
        c.text(TINY, 63 - TINY.measure(fps_t) - self.FPS_GAP, 1, label, w.DIM, align="right")
        # row 2: 10:42 PM ........ [icon] 11°
        text, ampm = w.hhmm(t, ctx.settings.get("time_format", "12h"))
        c.text(SMALL, 1, 9, text, w.FG)
        time_end = 1 + SMALL.measure(text)
        if ampm:
            ax = time_end + 1                 # AM/PM follows the actual time (7:34 is narrower)
            c.text(TINY, ax, 11, ampm, w.DIM)
            time_end = ax + TINY.measure(ampm)
        cur = ctx.get("weather").get("current") or {}
        temp = w.temp_text(cur.get("temp_c"), ctx.settings.get("temperature_unit", "fahrenheit"))
        icon_x, text_x, font, ty = self.weather_block(time_end, temp)
        if icon_x is not None:
            icons.draw_weather(c, cur.get("kind", "unknown"), icon_x, 9)
        if text_x is not None:
            c.text(font, text_x, ty, temp, w.FG if cur.get("temp_c") is not None else w.DIM)
        for i, (key, label, color) in enumerate((("cpu", "CPU", w.CPU_C), ("gpu", "GPU", w.GPU_C),
                                                 ("ram", "RAM", w.RAM_C))):
            y = 19 + i * 10
            c.text(TINY, 1, y, label, w.DIM)
            c.text(TINY, 63, y, w.pct_text(m.get(key)), w.metric_color(m.get(key)), align="right")
            w.bar(c, 1, y + 6, 62, 2, m.get(key), color, heat=ctx.settings.get("metric_heat", "gradient"))
        return c

    def draw_second(self, c, ctx, second):
        text, _ = w.hhmm(ctx.local(), ctx.settings.get("time_format", "12h"))
        if second % 2 and ":" in text:   # blink the colon without shifting the digits
            cx = 1 + SMALL.measure(text[: text.index(":")]) + SMALL.spacing
            c.rect(cx, 9, SMALL.glyph(":").width, 7, (0, 0, 0))
        w.seconds_rail(c, 51, second)
        return c


class SystemScreen(Screen):
    id = "system"
    name = "System Monitor"
    description = "FPS top right; GPU, CPU and RAM rows with tick bars and percent (stock 'system_performance')"
    needs = ("perf", "fps")
    badge_slot = (1, 1, 8, 5)
    parity = True
    stock_module = "system_performance"

    def tick_key(self, ctx):
        m = {**_metrics(ctx), **(ctx.extra.get("damped") or {})}
        return (_ikey(m["cpu"]), _ikey(m["gpu"]), _ikey(m["ram"]), _ikey(m["fps"]), m.get("fps_source"))

    def render_still(self, ctx):
        c = Canvas()
        m = {**_metrics(ctx), **(ctx.extra.get("damped") or {})}
        fps = m.get("fps")
        c.text(SMALL, 63, 1, "--" if fps is None else str(min(int(fps), 999)), w.GOOD if fps is not None else w.DIM,
               align="right")
        label = "HZ" if m.get("fps_source") == "display" else "FPS"
        c.text(TINY, 63 - SMALL.measure("000") - 2, 3, label, WHITE, align="right")
        for i, (key, lab, color) in enumerate((("gpu", "GPU", w.GPU_C), ("cpu", "CPU", w.CPU_C),
                                               ("ram", "RAM", w.RAM_C))):
            y = 12 + i * 14
            c.text(TINY, 1, y, lab, WHITE)
            c.text(SMALL, 63, y - 1, w.pct_text(m.get(key)), w.metric_color(m.get(key)), align="right")
            w.tick_bar(c, 1, y + 7, 21, m.get(key), color, heat=ctx.settings.get("metric_heat", "gradient"))
        return c
