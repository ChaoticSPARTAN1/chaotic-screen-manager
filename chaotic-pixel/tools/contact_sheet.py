#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Render every built-in screen with fixed inputs into one PNG contact sheet (8x scale by default).

    python3 tools/contact_sheet.py out.png [--scale 8]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chaotic_pixel.devtools.fixtures import fixed_context  # noqa: E402
from chaotic_pixel.gfx.canvas import Canvas  # noqa: E402
from chaotic_pixel.gfx.fonts import TINY  # noqa: E402
from chaotic_pixel.gfx.png import encode_png  # noqa: E402
from chaotic_pixel.screens.registry import BUILTIN_SCREENS  # noqa: E402


def build(scale: int = 8, cols: int = 4) -> Canvas:
    tiles = []
    for cls in BUILTIN_SCREENS:
        s = cls()
        frame = s.render(fixed_context(s)).frames[0]
        tiles.append((s.id, frame))
    pad, label = 2, 8
    tw, th = 64 + pad, 54 + pad + label
    rows = (len(tiles) + cols - 1) // cols
    sheet = Canvas(cols * tw, rows * th, fill=(24, 24, 28))
    for i, (sid, frame) in enumerate(tiles):
        x, y = (i % cols) * tw + 1, (i // cols) * th + 1
        sheet.text(TINY, x, y, sid.upper()[:15], (200, 200, 200))
        sheet.blit(frame, x, y + label)
    return sheet.scaled(scale) if scale > 1 else sheet


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--scale", type=int, default=8)
    a = ap.parse_args()
    Path(a.out).write_bytes(encode_png(build(a.scale)))
    print(a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
