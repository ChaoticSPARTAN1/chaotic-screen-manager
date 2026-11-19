# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Weather, Playtime, Countdown and Stopwatch screens."""

from __future__ import annotations

import datetime as dt

from ..core.hw import Content
from ..gfx import icons
from ..gfx.canvas import Canvas
from ..gfx.fonts import BIG, SMALL, TINY
from . import widgets as w
from .base import Screen

SHORT_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


class WeatherScreen(Screen):
    id = "weather"
    name = "Weather"
    description = "Date, condition, large art, temperature, humidity, wind and a 3-day forecast (stock 'weather')"
    needs = ("weather",)
    badge_slot = (55, 1, 8, 5)
    parity = True
    stock_module = "weather"

    def tick_key(self, ctx):
        v = ctx.get("weather")
        s = ctx.settings
        return (ctx.local().strftime("%Y%m%d"), repr(v.get("current")), repr(v.get("forecast")),
                s.get("temperature_unit"), s.get("measurement_system"))

    def render_still(self, ctx):
        c = Canvas()
        s = ctx.settings
        t = ctx.local()
        v = ctx.get("weather")
        cur = v.get("current") or {}
        unit = s.get("temperature_unit", "fahrenheit")
        c.text(TINY, 1, 1, f"{w.DAYS[t.weekday()]} {t.month}/{t.day}", w.DIM)
        icons.draw_weather(c, cur.get("kind", "unknown"), 1, 8, large=True)
        c.text(SMALL, 19, 8, w.temp_text(cur.get("temp_c"), unit), w.FG)
        c.text(TINY, 19, 17, (cur.get("word") or "NO DATA").upper(), w.ACCENT, max_width=44)
        hum = cur.get("humidity")
        wind = cur.get("wind_kmh")
        if wind is not None:
            sp = round(wind / 1.609) if s.get("measurement_system") == "imperial" else round(wind)
            wind_t = f"W{sp}"
        else:
            wind_t = "W--"
        c.text(TINY, 19, 24, f"H{'--' if hum is None else int(hum)}% {wind_t}", w.DIM, max_width=44)
        c.hline(0, 31, 64, w.FAINT)
        for i, day in enumerate((v.get("forecast") or [])[:3]):
            x = 1 + i * 21
            try:
                wd = dt.date.fromisoformat(day["date"]).weekday()
                label = SHORT_DAYS[wd]
            except (KeyError, ValueError):
                label = "--"
            c.text(TINY, x + 10, 33, label, w.DIM, align="center")
            icons.draw_weather(c, day.get("kind", "unknown"), x + 7, 39)
            c.text(TINY, x + 10, 48, w.temp_text(day.get("t_max_c"), unit), w.FG, align="center")
        return c


class PlaytimeScreen(Screen):
    id = "playtime"
    name = "Playtime"
    description = "Game title, session time with a moving second indicator, total hours (stock 'playtime')"
    needs = ("steam",)
    badge_slot = (55, 47, 8, 5)
    minute_animation = True
    parity = True
    stock_module = "playtime"

    def tick_key(self, ctx):
        v = ctx.get("steam")
        return (ctx.local().strftime("%Y%m%d%H%M"), v.get("running"), v.get("title"), v.get("session_minutes"),
                v.get("total_minutes"), v.get("last_title"))

    def render_base(self, ctx):
        c = Canvas()
        v = ctx.get("steam")
        running = v.get("running")
        title = v.get("title") if running else (v.get("last_title") or "NO GAME")
        color = w.FG if running else w.DIM
        for i, line in enumerate(SMALL.wrap(title or "GAME", 62, 2)):
            c.text(SMALL, 1, 1 + i * 9, line, color)
        icons.draw(c, icons.GAMEPAD, 1, 21)
        mins = int(v.get("session_minutes") or 0) if running else 0
        c.text(SMALL, 16, 20, f"{mins // 60}:{mins % 60:02d}", w.FG if running else w.DIM)
        c.text(TINY, 63, 22, "NOW" if running else "IDLE", w.ACCENT if running else w.DIM, align="right")
        c.rect(1, 31, 62, 1, w.FAINT)
        icons.draw(c, icons.TROPHY, 1, 37)
        total = v.get("total_minutes")
        c.text(SMALL, 11, 36, "--" if total is None else f"{total // 60}H", w.WARN)
        c.text(TINY, 11, 45, "TOTAL", w.DIM)
        return c

    def draw_second(self, c, ctx, second):
        if ctx.get("steam").get("running"):
            c.rect(1 + round(61 * second / 59), 30, 1, 3, w.ACCENT)
        return c


class CountdownScreen(Screen):
    id = "countdown"
    name = "Countdown"
    description = "Large remaining time, hourglass, progress bar and goal (stock 'countdown')"
    badge_slot = (55, 47, 8, 5)
    parity = True
    stock_module = "countdown"

    def _state(self, ctx):
        timers = getattr(ctx.app, "timers", None)
        return timers.countdown_state(ctx.now) if timers else {"running": False, "total": 0, "remaining": 0,
                                                                   "finished": False}

    def tick_key(self, ctx):
        st = self._state(ctx)
        blink = int(ctx.now * 2) % 2 if st.get("finished") else 0
        return (st["running"], st["total"], st["remaining"], st.get("finished"), blink)

    def render(self, ctx):
        st = self._state(ctx)
        if st.get("finished"):
            frames = []
            for on in (True, False):
                c = self._base(st)
                if on:
                    c.text(SMALL, 32, 16, "TIME UP", w.BAD, align="center")
                frames.append(c)
            return Content(frames, [500, 500], self.id)
        c = self._base(st)
        rem = st["remaining"]
        text = w.fmt_duration(rem)
        if rem >= 3600:
            c.text(SMALL, 32, 16, text, w.FG, align="center")
        else:
            c.text(BIG, 32 - BIG.measure(text) // 2, 11, text, w.FG if st["running"] else w.DIM)
        return Content.still(c, self.id)

    def _base(self, st):
        c = Canvas()
        c.text(TINY, 1, 1, "TIMER", w.DIM)
        icons.draw(c, icons.HOURGLASS, 58, 1)
        total = st["total"] or 0
        pct = 0 if not total else 100 * (total - st["remaining"]) / total
        w.bar(c, 1, 33, 62, 3, pct, w.WARN)
        c.text(TINY, 1, 41, f"GOAL {w.fmt_duration(total)}", w.DIM)
        return c


class StopwatchScreen(Screen):
    id = "stopwatch"
    name = "Stopwatch"
    description = "Elapsed time counting up against a scale (default 30 min) (stock 'chronograph')"
    badge_slot = (55, 47, 8, 5)
    parity = True
    stock_module = "chronograph"

    def _state(self, ctx):
        timers = getattr(ctx.app, "timers", None)
        return timers.stopwatch_state(ctx.now) if timers else {"running": False, "elapsed": 0, "scale": 1800}

    def tick_key(self, ctx):
        st = self._state(ctx)
        return (st["running"], st["elapsed"], st["scale"])

    def render_still(self, ctx):
        st = self._state(ctx)
        c = Canvas()
        c.text(TINY, 1, 1, "COUNT UP", w.DIM)
        icons.draw(c, icons.STOPWATCH, 58, 1)
        el = st["elapsed"]
        text = w.fmt_duration(el)
        if el >= 3600:
            c.text(SMALL, 32, 16, text, w.FG, align="center")
        else:
            c.text(BIG, 32 - BIG.measure(text) // 2, 11, text, w.FG if st["running"] else w.DIM)
        scale = st["scale"] or 1800
        w.bar(c, 1, 33, 62, 3, 100 * min(el, scale) / scale, w.ACCENT)
        c.text(TINY, 1, 41, f"SCALE {w.fmt_duration(scale)}", w.DIM)
        return c

