# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Screen plugin API.

A screen is one class. It declares ``id``, ``name``, ``params_schema``, the providers it
``needs`` and a free 5x5 ``badge_slot``; it implements ``tick_key`` (cheap, called at
10 Hz; a change triggers a render) and ``render`` (returns a :class:`Content`).

Minute-animated screens (clock, dashboard, playtime) set ``minute_animation = True`` and
implement ``render_second(ctx, second)``; the base class turns that into one upload per
minute: frames from the landing second to second 59 at 1000 ms each.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from ..core.hw import Content
from ..gfx.canvas import Canvas
from ..data import timeutil


@dataclass
class RenderContext:
    now: float
    settings: dict
    params: dict
    data: dict                      # provider id -> value dict
    app: object = None              # timers, assets, agents (None in unit tests that don't need it)
    land_second: int | None = None  # second at which the upload is expected to complete
    extra: dict = field(default_factory=dict)

    def local(self, epoch: float | None = None) -> dt.datetime:
        s = self.settings
        return timeutil.local_now(self.now if epoch is None else epoch, s.get("timezone", "system"),
                                  s.get("auto_dst", True))

    def get(self, provider: str) -> dict:
        return self.data.get(provider) or {}


class Screen:
    id: str = ""
    name: str = ""
    description: str = ""
    params_schema: dict = {"type": "object", "properties": {}, "additionalProperties": False}
    needs: tuple[str, ...] = ()
    badge_slot: tuple[int, int, int, int] = (56, 49, 8, 5)
    min_interval_ms: int = 250
    minute_animation: bool = False
    parity: bool = False            # True for stock-parity screens (cycle default list)
    stock_module: str | None = None

    def tick_key(self, ctx: RenderContext):
        return None

    def render(self, ctx: RenderContext) -> Content:
        if self.minute_animation:
            start = ctx.land_second if ctx.land_second is not None else ctx.local().second
            start = max(0, min(59, start))
            base = self.render_base(ctx)   # static part drawn once; each second only adds its overlay
            frames = [self.draw_second(base.copy(), ctx, s) for s in range(start, 60)]
            return Content(frames, [1000] * len(frames), self.id)
        return Content.still(self.render_still(ctx), self.id)

    def render_base(self, ctx: RenderContext) -> Canvas:
        """Minute animations: everything that does not change within the minute."""
        return Canvas()

    def draw_second(self, canvas: Canvas, ctx: RenderContext, second: int) -> Canvas:
        """Minute animations: draw the per-second elements onto a copy of the base frame."""
        return canvas

    def render_second(self, ctx: RenderContext, second: int) -> Canvas:
        return self.draw_second(self.render_base(ctx), ctx, second)

    def render_still(self, ctx: RenderContext) -> Canvas:
        return Canvas()

    def describe(self) -> dict:
        return {"id": self.id, "name": self.name, "description": self.description,
                "params_schema": self.params_schema, "needs": list(self.needs), "badge_slot": list(self.badge_slot),
                "stock_module": self.stock_module, "parity": self.parity}
