# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Title + body text, held on the panel until something else is shown."""
from __future__ import annotations

from . import _draw

ID = "note"
TITLE = "Note"
REFRESH_SECONDS = None
OPTIONS = {"title": {"type": "string", "default": ""}, "body": {"type": "string", "default": ""}}


def render(ctx):
    image, draw = _draw.canvas(ctx.main)
    top = 28
    if ctx.options.get("title"):
        top = _draw.header(ctx.main, draw, _draw.wrap(ctx.main, draw, ctx.options["title"], ctx.main.F(34), 590, 1)[0])
    font = ctx.main.FR(26)
    for i, line in enumerate(_draw.wrap(ctx.main, draw, ctx.options.get("body", ""), font, 592, 11)):
        draw.text((28, top + i * 34), line, fill="black", font=font)
    return image
