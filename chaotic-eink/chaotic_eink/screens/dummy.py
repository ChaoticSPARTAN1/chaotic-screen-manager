# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Test-only screen with a 120 s cadence (hidden unless CHAOTIC_EINK_TEST=1)."""
from __future__ import annotations

from . import _draw

ID = "dummy"
TITLE = "Dummy (tests)"
REFRESH_SECONDS = 120
HIDDEN = True
OPTIONS = {"label": {"type": "string", "default": "dummy"}}
RENDERS = {"count": 0}


def render(ctx):
    RENDERS["count"] += 1
    image, draw = _draw.canvas(ctx.main)
    draw.text((40, 40), f"{ctx.options.get('label')} {ctx.now:%H:%M:%S}", fill="black", font=ctx.main.F(40))
    draw.rectangle((40, 120, 600, 440), outline="black", width=4)
    return image
