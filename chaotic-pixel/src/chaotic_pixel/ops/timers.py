# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Countdown and stopwatch operations (stock /v1/timer/countdown and /v1/timer/chronograph)."""

from __future__ import annotations

from ..core.registry import OpError, op
from ..core.schema import obj, s_bool, s_enum, s_int
from ..core.timers import MAX_SECONDS, PRESETS


@op("countdown_start", "Start a countdown and show it. Give total_seconds, hours/minutes/seconds, or a preset "
    "(5m, 10m, 20m, 30m).",
    obj({"total_seconds": s_int(minimum=1, maximum=MAX_SECONDS), "hours": s_int(minimum=0, maximum=99),
         "minutes": s_int(minimum=0, maximum=59999), "seconds": s_int(minimum=0, maximum=359999),
         "preset": s_enum(list(PRESETS)), "activate": s_bool(default=True)}), hardware=True)
def countdown_start(app, p):
    if p.get("preset"):
        total = PRESETS[p["preset"]]
    elif p.get("total_seconds"):
        total = p["total_seconds"]
    else:
        total = p.get("hours", 0) * 3600 + p.get("minutes", 0) * 60 + p.get("seconds", 0)
    if not 1 <= total <= MAX_SECONDS:
        raise OpError("invalid_params", f"total must be 1..{MAX_SECONDS} seconds")
    st = app.timers.countdown_start(total)
    if p["activate"]:
        app.activate("countdown")
    app.scheduler.force()
    return st


@op("countdown_stop", "Stop (pause) the countdown.", hardware=True)
def countdown_stop(app, p):
    st = app.timers.countdown_stop()
    app.scheduler.force()
    return st


@op("countdown_get", "Countdown state: running, total, remaining, finished.", read_only=True)
def countdown_get(app, p):
    return app.timers.countdown_state()


@op("stopwatch_start", "Start (from zero or resume) the stopwatch and show it. total_seconds is the scale of the "
    "progress bar and the auto-stop limit (default 30 min, at most 99:59:59).",
    obj({"total_seconds": s_int(minimum=1, maximum=MAX_SECONDS, default=1800), "activate": s_bool(default=True)}),
    hardware=True)
def stopwatch_start(app, p):
    st = app.timers.stopwatch_start(p["total_seconds"])
    if p["activate"]:
        app.activate("stopwatch")
    app.scheduler.force()
    return st


@op("stopwatch_stop", "Pause the stopwatch.", hardware=True)
def stopwatch_stop(app, p):
    st = app.timers.stopwatch_stop()
    app.scheduler.force()
    return st


@op("stopwatch_reset", "Reset the stopwatch to zero.", hardware=True)
def stopwatch_reset(app, p):
    st = app.timers.stopwatch_reset()
    app.scheduler.force()
    return st


@op("stopwatch_get", "Stopwatch state: running, elapsed, scale.", read_only=True)
def stopwatch_get(app, p):
    return app.timers.stopwatch_state()
