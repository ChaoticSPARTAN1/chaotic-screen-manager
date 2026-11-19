# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""A flower for empty tiles: shown when a screen has no preview yet (new installs, a panel that is
not connected, no albums), each in its screen's own style.

* ``eink``  -- black ink line art on paper, like the E-Ink panel draws it (SVG, rendered by
  rsvg-convert);
* ``pixel`` -- a 64x54 LED-matrix sprite, drawn here pixel by pixel and shown with crisp whole-number
  zoom like the real Pixel preview;
* ``color`` -- a full-colour flower in the Chaotic orange -> magenta palette (SVG).

All original artwork, generated from code.  Stdlib only.
"""
from __future__ import annotations

import math

from .art import CHAOS, PAPER

PIXEL_W, PIXEL_H = 64, 54

CAPTIONS = {
    "eink": "Your E-Ink screen shows up here",
    "pixel": "Your Pixel screen shows up here",
    "photos": "Make your first album",
}


def style_for(tile_id: str, kind: str = "") -> str:
    if tile_id == "pixel" or kind == "pixel":
        return "pixel"
    if tile_id == "eink" or kind == "eink":
        return "eink"
    return "color"


def caption_for(tile_id: str) -> str:
    return CAPTIONS.get(tile_id, "This screen shows up here")


# -- shared geometry -----------------------------------------------------------------------------

def _petal_path(cx: float, cy: float, length: float, width: float, angle: float) -> str:
    """One petal: a pointed oval from the centre outwards, rotated by ``angle`` degrees."""
    a = math.radians(angle)
    ca, sa = math.cos(a), math.sin(a)

    def p(u: float, v: float) -> str:       # u along the petal, v across it
        return f"{cx + u * ca - v * sa:.1f},{cy + u * sa + v * ca:.1f}"
    base, tip = length * 0.18, length
    return (f"M{p(base, 0)} C{p(length * 0.35, width)} {p(length * 0.85, width * 0.9)} {p(tip, 0)} "
            f"C{p(length * 0.85, -width * 0.9)} {p(length * 0.35, -width)} {p(base, 0)}Z")


def _seeds(cx: float, cy: float, r: float, n: int) -> list[tuple[float, float, float]]:
    """Sunflower seed spiral (golden angle): (x, y, dot radius)."""
    out = []
    golden = math.pi * (3 - math.sqrt(5))
    for i in range(1, n + 1):
        d = r * math.sqrt(i / n) * 0.92
        t = i * golden
        out.append((cx + d * math.cos(t), cy + d * math.sin(t), r * (0.035 + 0.03 * (i / n))))
    return out


def _layout(w: int, h: int) -> dict:
    s = min(w, h * 1.05)
    cx, cy = w / 2, h * 0.40
    return {"s": s, "cx": cx, "cy": cy, "petal": s * 0.27, "pw": s * 0.075, "core": s * 0.095,
            "stem_bottom": h * 0.97}


# -- SVG flowers ------------------------------------------------------------------------------------

def _stem_and_leaves(L: dict, stroke: str, fill: str, sw: float, veins: bool) -> str:
    cx, cy, s, bottom = L["cx"], L["cy"], L["s"], L["stem_bottom"]
    stem = (f'<path d="M{cx:.1f},{cy + L["core"]:.1f} C{cx - s * 0.03:.1f},{cy + s * 0.25:.1f} '
            f'{cx + s * 0.04:.1f},{bottom - s * 0.15:.1f} {cx:.1f},{bottom:.1f}" fill="none" '
            f'stroke="{stroke}" stroke-width="{sw * 1.6:.1f}" stroke-linecap="round"/>')
    leaves = []
    for side, y in ((-1, cy + s * 0.36), (1, cy + s * 0.48)):
        x0 = cx + side * s * 0.005
        tip = (x0 + side * s * 0.22, y - s * 0.08)
        d = (f"M{x0:.1f},{y:.1f} C{x0 + side * s * 0.06:.1f},{y - s * 0.10:.1f} "
             f"{tip[0] - side * s * 0.06:.1f},{tip[1] - s * 0.04:.1f} {tip[0]:.1f},{tip[1]:.1f} "
             f"C{tip[0] - side * s * 0.04:.1f},{tip[1] + s * 0.07:.1f} {x0 + side * s * 0.08:.1f},{y + s * 0.04:.1f} "
             f"{x0:.1f},{y:.1f}Z")
        leaves.append(f'<path d="{d}" fill="{fill}" stroke="{stroke}" stroke-width="{sw:.1f}" '
                      f'stroke-linejoin="round"/>')
        if veins:
            leaves.append(f'<path d="M{x0:.1f},{y:.1f} Q{(x0 + tip[0]) / 2:.1f},{y - s * 0.06:.1f} '
                          f'{tip[0]:.1f},{tip[1]:.1f}" fill="none" stroke="{stroke}" '
                          f'stroke-width="{sw * 0.6:.1f}" stroke-linecap="round"/>')
    return stem + "".join(leaves)


def flower_svg(style: str, w: int, h: int, bg: str = "#0f0f16") -> str:
    """The ``eink`` or ``color`` flower as an SVG document of w x h pixels.

    Opaque on ``bg`` (the tile's screen colour): Tk photo images cannot blend partial alpha, so the
    colour flower's glow is painted onto the background here instead."""
    L = _layout(w, h)
    cx, cy, s = L["cx"], L["cy"], L["s"]
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">']
    if style == "eink":
        ink, sw = "#111111", max(1.5, s * 0.012)
        parts.append(f'<rect width="{w}" height="{h}" fill="{PAPER}"/>')
        # ground: a few hatched strokes like a pen sketch
        for i in range(7):
            gx = cx - s * 0.30 + i * s * 0.10
            parts.append(f'<path d="M{gx:.1f},{L["stem_bottom"]:.1f} l{s * 0.035:.1f},{-s * 0.045:.1f}" '
                         f'stroke="{ink}" stroke-width="{sw * 0.7:.1f}" stroke-linecap="round"/>')
        parts.append(_stem_and_leaves(L, ink, PAPER, sw, veins=True))
        for k in range(14):                  # petals: white with a centre vein
            ang = k * 360 / 14 - 90
            parts.append(f'<path d="{_petal_path(cx, cy, L["petal"], L["pw"], ang)}" fill="#ffffff" '
                         f'stroke="{ink}" stroke-width="{sw:.1f}" stroke-linejoin="round"/>')
            a = math.radians(ang)
            x1, y1 = cx + L["petal"] * 0.35 * math.cos(a), cy + L["petal"] * 0.35 * math.sin(a)
            x2, y2 = cx + L["petal"] * 0.78 * math.cos(a), cy + L["petal"] * 0.78 * math.sin(a)
            parts.append(f'<path d="M{x1:.1f},{y1:.1f} L{x2:.1f},{y2:.1f}" stroke="{ink}" '
                         f'stroke-width="{sw * 0.5:.1f}" stroke-linecap="round"/>')
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{L["core"]:.1f}" fill="#ffffff" '
                     f'stroke="{ink}" stroke-width="{sw:.1f}"/>')
        for x, y, r in _seeds(cx, cy, L["core"], 70):            # stippled centre
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.2f}" fill="{ink}"/>')
    else:
        orange, red, magenta = CHAOS
        sw = max(1.0, s * 0.006)
        parts.append(
            '<defs>'
            f'<radialGradient id="glow"><stop offset="0" stop-color="{magenta}" stop-opacity="0.30"/>'
            f'<stop offset="1" stop-color="{magenta}" stop-opacity="0"/></radialGradient>'
            f'<linearGradient id="petal" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{orange}"/>'
            f'<stop offset="0.55" stop-color="{red}"/><stop offset="1" stop-color="{magenta}"/></linearGradient>'
            f'<linearGradient id="petalback" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#9a3412"/>'
            f'<stop offset="1" stop-color="#701a75"/></linearGradient>'
            '<radialGradient id="core" cx="0.4" cy="0.35"><stop offset="0" stop-color="#fde68a"/>'
            '<stop offset="0.6" stop-color="#f59e0b"/><stop offset="1" stop-color="#78350f"/></radialGradient>'
            '<linearGradient id="leaf" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#4ade80"/>'
            '<stop offset="1" stop-color="#15803d"/></linearGradient>'
            '</defs>')
        parts.append(f'<rect width="{w}" height="{h}" fill="{bg}"/>')
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{s * 0.48:.1f}" fill="url(#glow)"/>')
        parts.append(_stem_and_leaves(L, "#166534", "url(#leaf)", sw * 2.2, veins=False))
        for k in range(12):                  # back layer, offset half a petal
            ang = k * 30 + 15 - 90
            parts.append(f'<path d="{_petal_path(cx, cy, L["petal"] * 0.92, L["pw"] * 1.05, ang)}" '
                         f'fill="url(#petalback)"/>')
        for k in range(12):
            ang = k * 30 - 90
            parts.append(f'<path d="{_petal_path(cx, cy, L["petal"], L["pw"], ang)}" fill="url(#petal)" '
                         f'stroke="#ffffff" stroke-opacity="0.25" stroke-width="{sw:.1f}"/>')
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{L["core"]:.1f}" fill="url(#core)"/>')
        for x, y, r in _seeds(cx, cy, L["core"], 55):
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.2f}" fill="#78350f" fill-opacity="0.55"/>')
    parts.append("</svg>")
    return "".join(parts)


# -- the LED sprite ---------------------------------------------------------------------------------

def _mix(a: tuple, b: tuple, t: float) -> tuple:
    t = max(0.0, min(1.0, t))
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def _hex(c: tuple) -> str:
    return "#%02x%02x%02x" % c


def pixel_rows(bg: str = "#000000") -> list[list[str]]:
    """64x54 colours: a flower lit like LEDs; unlit LEDs take ``bg`` (the tile's screen colour)."""
    black = tuple(int(bg[i:i + 2], 16) for i in (1, 3, 5))
    orange, red, magenta = ((251, 146, 60), (239, 68, 68), (192, 38, 211))
    rows = [[black] * PIXEL_W for _ in range(PIXEL_H)]
    cx, cy = 31.5, 19.5
    # stem and leaves
    for y in range(27, PIXEL_H - 2):
        sway = round(math.sin((y - 27) / 9) * 1.2)
        for dx in (0, 1):
            rows[y][31 + sway + dx] = (22, 163, 74)
    for side, lx, ly in ((-1, 25.5, 38.0), (1, 38.5, 43.0)):     # leaves: filled tilted ovals
        tilt = math.radians(-28 if side < 0 else 28)
        for y in range(PIXEL_H):
            for x in range(PIXEL_W):
                u = (x - lx) * math.cos(tilt) + (y - ly) * math.sin(tilt)
                v = -(x - lx) * math.sin(tilt) + (y - ly) * math.cos(tilt)
                if (u / 6.2) ** 2 + (v / 2.4) ** 2 <= 1:
                    rows[y][x] = _mix((74, 222, 128), (21, 128, 61), (v + 2.4) / 4.8)
    # grass
    for x in range(14, 50):
        h = 1 + (x * 7 % 3)
        for y in range(PIXEL_H - h, PIXEL_H):
            rows[y][x] = (21, 128, 61) if (x + y) % 2 else (34, 197, 94)
    # petals: 10 rounded petals around the centre, coloured orange -> red -> magenta by angle
    for y in range(PIXEL_H):
        for x in range(PIXEL_W):
            dx, dy = x - cx, y - cy
            r = math.hypot(dx, dy)
            if r < 1e-6:
                continue
            ang = math.atan2(dy, dx)
            petal = abs(math.cos(5 * ang))           # 10 rounded lobes
            edge = 7.0 + 8.0 * petal ** 0.35
            if 4.0 < r <= edge:
                t = (math.sin(ang) + 1) / 2
                base = _mix(orange, red, t * 2) if t < 0.5 else _mix(red, magenta, (t - 0.5) * 2)
                shade = 0.55 + 0.45 * (1 - (r - 4) / max(1.0, edge - 4))
                rows[y][x] = _mix(black, base, shade if r < edge - 0.8 else shade * 0.75)
    # centre with a highlight
    for y in range(PIXEL_H):
        for x in range(PIXEL_W):
            r = math.hypot(x - cx, y - cy)
            if r <= 4.6:
                rows[y][x] = _mix((253, 224, 71), (180, 83, 9), r / 4.6)
    rows[17][30] = rows[18][29] = (255, 251, 235)
    return [[_hex(c) for c in row] for row in rows]
