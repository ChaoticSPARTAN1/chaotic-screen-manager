# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Shown for 60 s when a new health attention item appears."""
from __future__ import annotations

from . import _draw

ID = "attention"
TITLE = "Needs attention"
REFRESH_SECONDS = None
OPTIONS = {"reason": {"type": "string", "default": ""}, "code": {"type": "string", "default": ""}}


def render(ctx):
    image, draw = _draw.canvas(ctx.main)
    draw.rectangle((12, 12, _draw.W - 12, _draw.H - 12), outline="black", width=6)
    draw.ellipse((40, 40, 120, 120), fill="black")
    draw.rectangle((74, 56, 86, 92), fill="white")
    draw.rectangle((74, 100, 86, 110), fill="white")
    draw.text((140, 52), "Chaotic E-Ink", fill="black", font=ctx.main.F(34))
    draw.text((140, 92), "needs attention", fill="black", font=ctx.main.FR(26))
    font = ctx.main.FR(26)
    for i, line in enumerate(_draw.wrap(ctx.main, draw, ctx.options.get("reason") or "See the Chaotic menu.", font, 560, 7)):
        draw.text((44, 160 + i * 34), line, fill="black", font=font)
    draw.text((44, 420), "Open the Chaotic menu for details.", fill="black", font=ctx.main.F(22))
    return image
