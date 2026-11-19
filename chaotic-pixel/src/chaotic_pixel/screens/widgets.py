# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Reusable drawing pieces shared by the built-in screens."""

from __future__ import annotations

import datetime as dt

from ..gfx.canvas import Canvas, Color
from ..gfx.fonts import BIG, SMALL, TINY

FG: Color = (235, 235, 235)
DIM: Color = (110, 110, 125)
FAINT: Color = (40, 40, 50)
ACCENT: Color = (96, 165, 250)
GOOD: Color = (52, 211, 153)
WARN: Color = (251, 191, 36)
BAD: Color = (248, 80, 80)
CPU_C: Color = (96, 165, 250)
GPU_C: Color = (52, 211, 153)
RAM_C: Color = (192, 132, 252)

DAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def date_line(t: dt.datetime, weekday: bool = True) -> str:
    s = f"{MONTHS[t.month - 1]} {t.day}"
    return f"{DAYS[t.weekday()]} {s}" if weekday else s


def hhmm(t: dt.datetime, fmt: str) -> tuple[str, str]:
    if fmt == "24h":
        return f"{t.hour:02d}:{t.minute:02d}", ""
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d}", ("AM" if t.hour < 12 else "PM")


def big_time(c: Canvas, text: str, cx: int, y: int, colon_on: bool, color: Color = FG) -> None:
    """Draw HH:MM in the 10x14 font centred on cx; the colon blinks without moving the digits."""
    x = cx - BIG.measure(text) // 2
    for ch in text:
        if ch != ":" or colon_on:
            c.text(BIG, x, y, ch, color)
        x += BIG.glyph(ch).width + BIG.spacing


# Heat ramp: bars keep their cool colour, then run warm -> hot toward 100 %.
# "more of a transition visually along the bar" -> a long, smooth blend that starts
# at 35 % (bar's own colour) and eases through amber and orange to red at the far end.
HEAT_START = 0.35
HEAT_STOPS = ((0.62, (251, 191, 36)),    # amber
              (0.82, (249, 115, 22)),    # orange
              (1.00, (239, 50, 50)))     # red
HEAT_MODES = ("gradient", "whole", "off")


def heat_color(base: Color, t: float) -> Color:
    """Colour at fraction ``t`` (0..1): ``base`` up to HEAT_START, then amber -> orange -> red."""
    t = max(0.0, min(1.0, t))
    prev_t, prev_c = HEAT_START, base
    if t <= prev_t:
        return base
    for stop_t, stop_c in HEAT_STOPS:
        if t <= stop_t:
            k = (t - prev_t) / (stop_t - prev_t)
            k = k * k * (3 - 2 * k)               # smoothstep: no visible seams between stops
            return tuple(int(round(prev_c[i] + (stop_c[i] - prev_c[i]) * k)) for i in range(3))
        prev_t, prev_c = stop_t, stop_c
    return HEAT_STOPS[-1][1]


def bar(c: Canvas, x: int, y: int, w: int, h: int, pct: float | None, color: Color, track: Color = FAINT,
        heat: str = "off") -> None:
    c.rect(x, y, w, h, track)
    if pct is None:
        return
    p = max(0.0, min(100.0, pct)) / 100.0
    fill = max(0, min(w, round(w * p)))
    if not fill:
        return
    if heat == "gradient":                     # each column coloured by its position on the bar
        for i in range(fill):
            c.rect(x + i, y, 1, h, heat_color(color, (i + 0.5) / w))
    else:
        c.rect(x, y, fill, h, heat_color(color, p) if heat == "whole" else color)


def tick_bar(c: Canvas, x: int, y: int, ticks: int, pct: float | None, color: Color, h: int = 4,
             heat: str = "off") -> None:
    """Segmented bar: ``ticks`` cells of 2 px with 1 px gaps."""
    p = 0.0 if pct is None else max(0.0, min(100.0, pct)) / 100.0
    lit = 0 if pct is None else round(ticks * p)
    for i in range(ticks):
        if i >= lit:
            col = FAINT
        elif heat == "gradient":
            col = heat_color(color, (i + 0.5) / ticks)
        elif heat == "whole":
            col = heat_color(color, p)
        else:
            col = color
        c.rect(x + i * 3, y, 2, h, col)


def seconds_rail(c: Canvas, y: int, second: int, color: Color = ACCENT, x: int = 2, length: int = 60) -> None:
    c.rect(x, y, length, 1, FAINT)
    if second > 0:
        c.rect(x, y, min(length, second), 1, color)
    c.pixel(x + min(length - 1, second), y, FG)


def pct_text(v) -> str:
    return "--" if v is None else f"{int(round(v))}%"


def fmt_duration(seconds: int, force_hours: bool = False) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h or force_hours:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def metric_color(pct) -> Color:
    if pct is None:
        return DIM
    return BAD if pct >= 90 else WARN if pct >= 75 else FG


def temp_text(temp_c, unit: str) -> str:
    if temp_c is None:
        return "--°"
    v = round(temp_c * 9 / 5 + 32) if unit == "fahrenheit" else round(temp_c)
    return f"{v}°"


__all__ = ["BIG", "SMALL", "TINY"]
