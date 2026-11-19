# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Refresh policy: how often the panel gets a new frame (design rule).

One small, pure scheduler replaces upstream's four-constant cadence table at the point
where it decides "is a refresh due?" (``EInkCore._scheduled_refresh_tick``).  The
upstream queue, worker, locks and render path are reused unchanged.

* ``scheduled`` (default): every target keeps its stock cadence, except 60-s ("live")
  targets, which use ``live_interval_sec`` (default 60 = stock).  While a game runs the
  cadence is raised to ``in_game_interval_sec``.  Frames are aligned to local wall-clock
  buckets (``floor(local_epoch / cadence)``), so ``300`` fires at :00, :05, :10 …, and a
  bucket is never swallowed by a long transfer.
* ``fast``: a new frame as soon as the previous transfer finished (+``fast_min_gap_sec``);
  identical frames are not re-sent.  While frames keep coming out identical (a static
  screen) the next render backs off (2 s, doubling, capped at 60 s) so a static target
  costs about one render per minute instead of five per second; a new wall-clock minute
  always wakes it (a clock face is never late), and any frame-update request, target
  change or real send resets the back-off.  With today's protocol every frame is a full
  refresh over a fresh BLE connection (~10-20 s); the transport seam (transport.py) is
  where a persistent-connection / partial-refresh stream would plug in later.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

LIVE_SEC = 60
FIRST_SECOND_GUARD = 1.0  # like upstream: never render a minute before its :01
FAST_IDLE_BACKOFF_START = 2.0  # seconds after the first identical fast frame
FAST_IDLE_BACKOFF_MAX = 60.0   # cap; the minute wake (fast_minute_turned) covers clocks


@dataclass(frozen=True)
class RefreshPlan:
    cadence: Optional[int]   # seconds; None in fast mode
    fast: bool
    min_gap: float = 0.0
    skip_identical: bool = True


def local_epoch(now: datetime) -> float:
    offset = now.utcoffset()
    return now.timestamp() + (offset.total_seconds() if offset else 0.0)


def bucket(now: datetime, cadence: int) -> int:
    return int(local_epoch(now) // cadence)


def offset_in_bucket(now: datetime, cadence: int) -> float:
    return local_epoch(now) % cadence


class RefreshPolicy:
    def __init__(self, config_getter: Callable[[], dict], stock_cadence: Callable[[tuple], Optional[int]],
                 in_game: Callable[[], bool] = lambda: False, extra_cadence: Callable[[tuple], Optional[int]] | None = None):
        self.config = config_getter
        self.stock_cadence = stock_cadence
        self.in_game = in_game
        self.extra_cadence = extra_cadence or (lambda target: None)

    def base_cadence(self, target: tuple) -> Optional[int]:
        extra = self.extra_cadence(target)
        if extra is not None:
            return extra
        return self.stock_cadence(target)

    def plan(self, target: tuple) -> Optional[RefreshPlan]:
        cfg = (self.config() or {}).get("refresh", {})
        base = self.base_cadence(target)
        if cfg.get("mode") == "fast" and (base is not None or self.fast_capable(target)):
            return RefreshPlan(None, True, float(cfg.get("fast_min_gap_sec", 0) or 0),
                               bool(cfg.get("fast_skip_identical", True)))
        if base is None:
            return None
        cadence = int(cfg.get("live_interval_sec", LIVE_SEC) or LIVE_SEC) if base == LIVE_SEC else int(base)
        if self.in_game():
            cadence = max(cadence, int(cfg.get("in_game_interval_sec", LIVE_SEC) or LIVE_SEC))
        return RefreshPlan(cadence, False)

    @staticmethod
    def fast_capable(target: tuple) -> bool:
        kind, module_id = target
        return (kind in ("module", "timeline") and module_id == 7) or kind == "chaotic"

    def describe(self, target: Optional[tuple]) -> dict:
        cfg = (self.config() or {}).get("refresh", {})
        plan = self.plan(target) if target else None
        return {"mode": cfg.get("mode", "scheduled"), "live_interval_sec": cfg.get("live_interval_sec", LIVE_SEC),
                "in_game_interval_sec": cfg.get("in_game_interval_sec", LIVE_SEC),
                "in_game": bool(self.in_game()), "target": list(target) if target else None,
                "effective_cadence_sec": plan.cadence if plan else None, "fast": bool(plan and plan.fast)}


def scheduled_due(plan: RefreshPlan, now: datetime, last_sent_at: Optional[datetime]) -> bool:
    """True when ``now`` is in a later bucket than the last frame sent for this target."""
    if plan.fast or plan.cadence is None:
        return False
    if offset_in_bucket(now, plan.cadence) < FIRST_SECOND_GUARD:
        return False
    if last_sent_at is None:
        return True
    return bucket(now, plan.cadence) > bucket(last_sent_at, plan.cadence)


def fast_idle_backoff(identical_streak: int, cap: float = FAST_IDLE_BACKOFF_MAX) -> float:
    """Extra wait before the next fast render after ``identical_streak`` identical frames
    in a row: 0, 2, 4, 8 … seconds, never more than ``cap``."""
    if identical_streak <= 0:
        return 0.0
    cap = max(FAST_IDLE_BACKOFF_START, float(cap))
    return min(cap, FAST_IDLE_BACKOFF_START * (2.0 ** min(identical_streak - 1, 30)))


def fast_minute_turned(now: datetime, last_render_minute: Optional[int]) -> bool:
    """True once per new local wall-clock minute (after its :01) since the last fast render:
    minute-resolution content (clock, calendar, game time) changes then."""
    if last_render_minute is None:
        return False
    return bucket(now, LIVE_SEC) > last_render_minute and offset_in_bucket(now, LIVE_SEC) >= FIRST_SECOND_GUARD


def fast_due(plan: RefreshPlan, now_mono: float, last_finished_mono: Optional[float],
             backoff: float = 0.0) -> bool:
    if not plan.fast:
        return False
    return last_finished_mono is None or now_mono - last_finished_mono >= max(plan.min_gap, backoff)
