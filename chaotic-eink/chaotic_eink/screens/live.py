# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Live CPU / GPU / RAM: a sample on every render, so every frame differs.

Upstream's performance module keeps one sample per minute (its graphs only change once
a minute), which makes fast mode skip almost every frame.  This screen samples on each
render and keeps a rolling history, so with ``refresh-rate fast`` the panel updates
back-to-back, about every 7 s, which is the transfer time of one frame.
"""
from __future__ import annotations

import collections
import time
from pathlib import Path

from . import _draw

ID = "live"
TITLE = "Live CPU / GPU / RAM"
REFRESH_SECONDS = 60          # scheduled mode: once a minute; fast mode: every frame
OPTIONS = {}

HISTORY = 40                  # samples kept for the graphs
_hist = {"cpu": collections.deque(maxlen=HISTORY), "gpu": collections.deque(maxlen=HISTORY)}
_cpu_prev: list = []          # own /proc/stat delta (upstream's reader is shared state)


def _cpu_percent() -> int:
    try:
        vals = [int(v) for v in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]
    except Exception:  # noqa: BLE001
        return 0
    idle, total = vals[3] + vals[4], sum(vals)
    if not _cpu_prev:
        _cpu_prev[:] = [total, idle]
        return 0
    dt, di = total - _cpu_prev[0], max(0, idle - _cpu_prev[1])
    if dt < 100:                      # < ~1 s of CPU time across all cores: too short to mean anything
        return _hist["cpu"][-1] if _hist["cpu"] else 0
    _cpu_prev[:] = [total, idle]
    return max(0, min(100, round(100 * (dt - di) / dt)))


def _graph(draw, box, values, fill):
    x0, y0, x1, y1 = box
    draw.rectangle(box, outline=fill, width=2)
    for pct in (25, 50, 75):                      # dotted guide lines
        y = y1 - (y1 - y0) * pct // 100
        for x in range(x0 + 4, x1 - 2, 6):
            draw.point((x, y), fill=fill)
    vals = list(values)
    if len(vals) < 2:
        return
    step = (x1 - x0 - 8) / (HISTORY - 1)
    off = HISTORY - len(vals)
    pts = [(x0 + 4 + (off + i) * step, y1 - 4 - (y1 - y0 - 8) * v / 100) for i, v in enumerate(vals)]
    draw.line(pts, fill=fill, width=3)


def render(ctx):
    main = ctx.main
    image, draw = _draw.canvas(main)
    cpu = _cpu_percent()
    gpu = int(main._read_gpu_percent())
    ram = int(main._read_memory_percent())
    _hist["cpu"].append(cpu)
    _hist["gpu"].append(gpu)
    black = "black"
    big, label, small = main.F(64), main.F(22), main.FR(18)
    # rows start below the brand strip / status row (y >= 48)
    for row, (name, val, key) in enumerate((("CPU", cpu, "cpu"), ("GPU", gpu, "gpu"))):
        top = 52 + row * 170
        draw.text((22, top), name, fill=black, font=label)
        draw.text((22, top + 26), f"{val}%", fill=black, font=big)
        _graph(draw, (232, top + 4, 626, top + 150), _hist[key], black)
    # RAM bar along the bottom
    y = 412
    draw.text((22, y), "RAM", fill=black, font=label)
    draw.rectangle((90, y + 2, 540, y + 24), outline=black, width=2)
    draw.rectangle((92, y + 4, 92 + int(446 * ram / 100), y + 22), fill=black)
    draw.text((626, y + 13), f"{ram}%", fill=black, font=label, anchor="rm")
    draw.text((22, 455), time.strftime("%H:%M:%S"), fill=black, font=small)
    return image
