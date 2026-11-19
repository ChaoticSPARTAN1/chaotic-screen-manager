# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Palettes: exact (<=256 colours) for screens, fixed RGB222 for imported media."""

from __future__ import annotations

from typing import Sequence

from .canvas import Canvas, Color, colors_in

PALETTE_222: list[Color] = [(r * 85, g * 85, b * 85) for r in range(4) for g in range(4) for b in range(4)]


def _snap222(v: int) -> int:
    return min(3, (v + 42) // 85) * 85


def snap_to_222(canvas: Canvas) -> Canvas:
    out = canvas.copy()
    table = bytes(_snap222(v) for v in range(256))
    out.buf[:] = out.buf.translate(table)
    return out


def quantize(frames: Sequence[Canvas], mode: str = "auto") -> tuple[list[Canvas], list[Color]]:
    """Return (frames, palette). ``auto`` keeps exact colours when <= 256 exist."""
    if mode in ("auto", "exact"):
        colors = colors_in(frames)
        if len(colors) <= 256:
            pal = sorted(colors)
            return list(frames), pal
        if mode == "exact":
            raise ValueError("more than 256 colours")
    snapped = [snap_to_222(f) for f in frames]
    used = sorted(colors_in(snapped))
    return snapped, used
