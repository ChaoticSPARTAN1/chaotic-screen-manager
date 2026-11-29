# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Scheduler: decides what the panel shows and when to re-render.

At 10 Hz it asks the effective screen for its ``tick_key`` (cheap); only a changed key
(or an expired overlay, a new badge state, ``refresh_now``) causes a render. Results go
to the hardware controller, which dedupes, rate-limits and uploads.

Effective view, highest first:
  1. a temporary card/content (``notify``, ``show_text duration_s`` ...), until it expires;
  2. a temporary screen override (``set_screen duration_s``), until it expires;
  3. the active screen (persisted, or set by automation for the current game).
The agent badge (badge only, never a takeover) is composited on top of 2 and 3.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from ..core.hw import Content
from ..screens.base import RenderContext
from ..screens.content import composite_badge
from . import log

LOG = log.get("scheduler")
METRIC_KEYS = ("cpu", "gpu", "ram")


@dataclass
class Overlay:
    kind: str                 # "content" | "screen"
    until: float
    label: str
    content: Content | None = None
    screen: str | None = None
    params: dict | None = None


def damp(prev: dict | None, cur: dict, threshold: float) -> dict:
    """Do Not Disturb: hold each metric until it moves by >= threshold points."""
    if prev is None:
        return dict(cur)
    out = dict(cur)
    for k in METRIC_KEYS:
        a, b = prev.get(k), cur.get(k)
        if a is not None and b is not None and abs(b - a) < threshold:
            out[k] = a
    return out


class Scheduler:
    def __init__(self, app, clock=time.time, mono=time.monotonic) -> None:
        self.app = app
        self.clock = clock
        self.mono = mono
        self.overlays: list[Overlay] = []
        self.lock = threading.RLock()
        self._last_key = None
        self._last_render = -1e9
        self._rendered_metrics: dict | None = None
        self._consumer_needs: tuple = ()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.renders = 0
        self.last_view: dict = {}
        # every view change (force/push/clear) bumps ``requested``; a render started after it sets
        # ``served`` -- get_preview waits on this so it never returns the previous screen's frames
        self.requested = 0
        self.served = 0
        self._repaint_request = 0

    # ---- control ------------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(2)

    def force(self, *, repaint: bool = False) -> None:
        with self.lock:
            self.requested += 1
            if repaint:
                self._repaint_request = self.requested

    def wait_rendered(self, timeout: float = 2.0) -> bool:
        """Block until every view change requested so far has been rendered (or ``timeout``)."""
        target = self.requested
        if self.served >= target:
            return True
        if not (self._thread and self._thread.is_alive()):
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.served >= target:
                return True
            time.sleep(0.02)
        return self.served >= target

    def push_content(self, content: Content, duration_s: float, label: str) -> None:
        with self.lock:
            self.overlays = [o for o in self.overlays if o.kind != "content"]
            self.overlays.append(Overlay("content", self.clock() + duration_s, label, content=content))
            self.requested += 1

    def push_screen(self, screen: str, params: dict, duration_s: float) -> None:
        with self.lock:
            self.overlays = [o for o in self.overlays if o.kind != "screen"]
            self.overlays.append(Overlay("screen", self.clock() + duration_s, screen, screen=screen, params=params))
            self.requested += 1

    def clear(self) -> int:
        with self.lock:
            n = len(self.overlays)
            self.overlays = []
            self.requested += 1
            return n

    # ---- view ----------------------------------------------------------------------------
    def effective(self) -> tuple[str, Overlay | None, str, dict]:
        now = self.clock()
        with self.lock:
            self.overlays = [o for o in self.overlays if o.until > now]
            content = next((o for o in self.overlays if o.kind == "content"), None)
            scr = next((o for o in self.overlays if o.kind == "screen"), None)
        if content:
            return "content", content, "", {}
        if scr:
            return "screen", scr, scr.screen, scr.params or {}
        sid, params = self.app.active_screen()
        return "active", None, sid, params

    def _context(self, screen, params: dict, now: float) -> RenderContext:
        app = self.app
        data = {pid: app.providers.value(pid) for pid in screen.needs}
        ctx = RenderContext(now=now, settings=app.config.settings, params=params, data=data, app=app)
        s = ctx.settings
        if "perf" in screen.needs:
            cur = {**data.get("perf", {}), "fps": data.get("fps", {}).get("fps"),
                   "fps_source": data.get("fps", {}).get("fps_source")}
            previous = self._rendered_metrics if self.last_view.get("screen") == screen.id else None
            ctx.extra["damped"] = (damp(previous, cur, float(s.get("threshold_pp", 6)))
                                   if s.get("do_not_disturb") else cur)
        if screen.minute_animation:
            ctx.land_second = int(ctx.local(now + 0.6).second)
        return ctx

    def badge(self) -> dict | None:
        s = self.app.config.settings.get("agent", {})
        if s.get("overlay", "badge") == "off":
            return None
        return self.app.agents.badge(s.get("done_badge_s", 8), s.get("error_badge_s", 15))

    def tick(self) -> bool:
        """One scheduling step. Returns True when something was rendered."""
        app = self.app
        with self.lock:
            req = self.requested      # requests arriving during this render belong to the next tick
            force = req > self.served
            repaint = self._repaint_request > self.served
        now = self.clock()
        kind, overlay, sid, params = self.effective()
        badge = self.badge()
        conflict = app.owner.conflict if app.config.settings.get("doctor_glyph", True) else None
        if kind == "content":
            presentation = ("content", id(overlay), conflict)
            key = (presentation,)
            screen = None
        else:
            screen = app.screens.screens.get(sid) or app.screens.screens["clock"]
            needs = tuple(screen.needs)
            if needs != self._consumer_needs:
                app.providers.release("screen", set(self._consumer_needs) - set(needs))
                app.providers.acquire("screen", needs)
                self._consumer_needs = needs
            ctx = self._context(screen, params, now)
            presentation = (kind, sid, repr(sorted(params.items())),
                            None if sid == "agent_status" else (badge or {}).get("state"),
                            (badge or {}).get("source"), conflict)
            try:
                key = (presentation, screen.tick_key(ctx))
            except Exception as exc:
                LOG.warning("tick_key of %s failed: %s", sid, exc)
                key = (presentation, "error", str(exc))
        min_gap = (screen.min_interval_ms if screen else 250) / 1000.0
        if sid == "system" and self._last_key and self._last_key[0] == presentation:
            # Distinct GIF uploads write flash on the original board. Pace
            # telemetry while allowing badges, warnings and screen changes through.
            min_gap = max(min_gap, 10.0)
        if not force and key == self._last_key:
            self.served = max(self.served, req)   # nothing changed: the shown frames are current
            return False
        if not force and self.mono() - self._last_render < min_gap:
            return False
        if kind == "content":
            content = overlay.content
        else:
            try:
                content = screen.render(ctx)
            except Exception as exc:
                LOG.exception("render of %s failed", sid)
                from ..screens.content import notify_card
                content = notify_card(f"{sid}: {exc}"[:80], "render error", icon="error")
            if badge and sid != "agent_status":
                content = composite_badge(content, screen.badge_slot, badge["state"], badge["source"])
        if conflict:
            frames = []
            for f in content.frames:
                f = f.copy()
                f.rect(62, 52, 2, 2, (240, 40, 40))
                frames.append(f)
            content = Content(frames, content.delays_ms, content.label, content.loop)
        self._last_key = key
        self._last_render = self.mono()
        self.renders += 1
        self.last_view = {"kind": kind, "screen": sid or None, "label": overlay.label if overlay else sid,
                          "badge": badge, "at": now}
        app.hw.show(content, force=repaint)
        # A transient sample can disappear while waiting for the next permitted
        # update. Only the metrics actually submitted belong in the baseline.
        self._rendered_metrics = ctx.extra.get("damped") if screen and content.label == sid else None
        self.served = max(self.served, req)
        return True

    def _run(self) -> None:
        last_slow = 0.0
        while not self._stop.is_set():
            try:
                self.tick()
                if self.mono() - last_slow >= 1.0:
                    last_slow = self.mono()
                    self.app.slow_tick()
            except Exception:
                LOG.exception("scheduler step failed")
            self._stop.wait(0.1)
