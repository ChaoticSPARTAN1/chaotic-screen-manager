# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Countdown and stopwatch state (persisted in config so a restart keeps a running timer)."""

from __future__ import annotations

import time

MAX_SECONDS = 359999  # 99:59:59
PRESETS = {"5m": 300, "10m": 600, "20m": 1200, "30m": 1800}


class Timers:
    def __init__(self, config, clock=time.time) -> None:
        self.config = config
        self.clock = clock

    # ---- countdown -------------------------------------------------------------------
    def countdown_start(self, total: int) -> dict:
        total = max(1, min(MAX_SECONDS, int(total)))
        self.config.set("timers.countdown", {"total": total, "started": self.clock(), "running": True,
                                             "remaining_at_stop": None})
        return self.countdown_state()

    def countdown_stop(self) -> dict:
        st = self.countdown_state()
        cd = self.config.get("timers.countdown") or {}
        cd.update(running=False, remaining_at_stop=st["remaining"])
        self.config.set("timers.countdown", cd)
        return self.countdown_state()

    def countdown_state(self, now: float | None = None) -> dict:
        cd = self.config.get("timers.countdown") or {}
        total = int(cd.get("total") or 0)
        if not cd:
            return {"running": False, "total": 0, "remaining": 0, "finished": False}
        if cd.get("running"):
            now = self.clock() if now is None else now
            remaining = max(0, total - int(now - cd["started"]))
        else:
            remaining = int(cd.get("remaining_at_stop") or 0)
        finished = bool(cd.get("running")) and remaining == 0
        return {"running": bool(cd.get("running")) and not finished, "total": total, "remaining": remaining,
                "finished": finished}

    # ---- stopwatch -------------------------------------------------------------------
    def stopwatch_start(self, scale: int = 1800) -> dict:
        sw = self.config.get("timers.stopwatch") or {}
        base = int(sw.get("elapsed_at_stop") or 0) if not sw.get("running") else self.stopwatch_state()["elapsed"]
        self.config.set("timers.stopwatch", {"running": True, "started": self.clock() - base,
                                             "scale": max(1, min(MAX_SECONDS, int(scale))), "elapsed_at_stop": None})
        return self.stopwatch_state()

    def stopwatch_stop(self) -> dict:
        st = self.stopwatch_state()
        sw = self.config.get("timers.stopwatch") or {}
        sw.update(running=False, elapsed_at_stop=st["elapsed"])
        self.config.set("timers.stopwatch", sw)
        return self.stopwatch_state()

    def stopwatch_reset(self) -> dict:
        sw = self.config.get("timers.stopwatch") or {}
        self.config.set("timers.stopwatch", {"running": False, "started": None, "scale": sw.get("scale", 1800),
                                             "elapsed_at_stop": 0})
        return self.stopwatch_state()

    def stopwatch_state(self, now: float | None = None) -> dict:
        sw = self.config.get("timers.stopwatch") or {}
        scale = int(sw.get("scale") or 1800)
        if sw.get("running"):
            now = self.clock() if now is None else now
            elapsed = int(now - sw["started"])
            if elapsed >= min(scale, MAX_SECONDS):   # auto-stop at the scale limit
                elapsed = min(scale, MAX_SECONDS)
                return {"running": False, "elapsed": elapsed, "scale": scale, "limit_reached": True}
            return {"running": True, "elapsed": elapsed, "scale": scale}
        return {"running": False, "elapsed": int(sw.get("elapsed_at_stop") or 0), "scale": scale}
