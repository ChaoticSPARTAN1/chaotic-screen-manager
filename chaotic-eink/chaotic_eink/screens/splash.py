# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Chaotic splash: shown once when the daemon takes the panel, so it is obvious at a
glance that Chaotic (not the stock JSAUX app) is driving it.  Also selectable by hand."""
from __future__ import annotations

from . import _draw

ID = "splash"
TITLE = "Chaotic splash"
REFRESH_SECONDS = None
OPTIONS = {"subtitle": {"type": "string", "default": "E-INK"}}


def _bold(main, size):
    return main.F(size)


def render(ctx):
    main = ctx.main
    image, draw = _draw.canvas(main)
    W, H = _draw.W, _draw.H
    cx = W // 2

    word = "CHAOTIC"
    font = _bold(main, 104)
    while draw.textlength(word, font=font) > W - 120 and font.size > 40:
        font = _bold(main, font.size - 4)
    word_w = draw.textlength(word, font=font)
    top = 150
    draw.text((cx, top), word, fill="black", font=font, anchor="mt")
    bbox = draw.textbbox((cx, top), word, font=font, anchor="mt")

    # jagged "chaos" rule under the wordmark: a deterministic zig-zag
    y = bbox[3] + 26
    x0, x1 = int(cx - word_w / 2), int(cx + word_w / 2)
    points, step, amp = [], 18, 9
    for i, x in enumerate(range(x0, x1 + 1, step)):
        points.append((x, y + (amp if i % 2 else -amp) * (1 if (i // 3) % 2 else 0.45)))
    draw.line(points, fill="black", width=5, joint="curve")

    sub = (ctx.options.get("subtitle") or "").upper()
    if sub:
        draw.text((cx, y + 34), sub, fill="black", font=main.F(30), anchor="mt")

    small = main.FR(16)
    draw.text((cx, H - 40), "Decky-free  ·  update-proof", fill="black", font=small, anchor="mm")
    return image
