# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Steam library art + app icon for Chaotic Screen Manager, as SVG (rendered with rsvg-convert).

Layout rule: every element owns its own
rectangle and nothing is drawn behind or across anything else.  Each layout below is built from
boxes, ``layout_boxes()`` returns them, and a test checks that no two boxes intersect and that
every box keeps a margin from the canvas edge.

Elements: the paper-white E-Ink panel (a little dashboard: date, battery, clock, two labelled bars,
a graph), the Pixel LED matrix (dashboard heat bars), the spaced CHAOTIC wordmark over the jagged
"chaos" rule from the E-Ink splash screen, and the SCREEN MANAGER subtitle.
"""
from __future__ import annotations

BG = "#101018"
INK = "#f5f5f4"
SUB = "#a1a1aa"
PAPER = "#f2f0e8"
BEZEL = "#3a3a48"
CHAOS = ("#fb923c", "#ef4444", "#c026d3")      # orange -> red -> magenta
HEAT = ("#22c55e", "#84cc16", "#eab308", "#f59e0b", "#f97316", "#ef4444")
FONT = "DejaVu Sans"

EINK_ASPECT = 480 / 648        # panel height / width
PIXEL_ASPECT = 54 / 64
# DejaVu Sans Bold advance widths (em) for the wordmark letters
_ADV = {"C": 0.734, "H": 0.837, "A": 0.774, "O": 0.850, "T": 0.682, "I": 0.372}
WORD = "CHAOTIC"
SUBTITLE = "SCREEN MANAGER"

# name -> (width, height, opaque)
SIZES = {"p": (600, 900, True), "": (920, 430, True), "_hero": (1920, 620, True),
         "_logo": (900, 300, False), "_icon": (256, 256, True)}


# -- geometry helpers --------------------------------------------------------------------------

def eink_box(x: float, y: float, w: float) -> tuple:
    """Outer box including the bezel (bezel = 3 % of the width on each side)."""
    b = w * 0.03
    return (x - b, y - b, x + w + b, y + w * EINK_ASPECT + b)


def pixel_box(x: float, y: float, w: float) -> tuple:
    b = w * 0.03
    return (x - b, y - b, x + w + b, y + w * PIXEL_ASPECT + b)


def word_metrics(size: float) -> tuple[float, float]:
    """(visual width, letter spacing) of the wordmark at ``size``."""
    spacing = size * 0.12
    return sum(_ADV[c] for c in WORD) * size + spacing * (len(WORD) - 1), spacing


def word_box(cx: float, top: float, size: float, rule: bool = True) -> tuple:
    width, _ = word_metrics(size)
    bottom = top + size * 0.74 + (size * 0.52 if rule else 0)   # cap height (+ rule below)
    return (cx - width / 2, top, cx + width / 2, bottom)


def sub_metrics(size: float) -> tuple[float, float]:
    spacing = size * 0.28
    # DejaVu Sans caps average ~0.70 em; space 0.318 em
    width = sum(0.318 if c == " " else 0.70 for c in SUBTITLE) * size + spacing * (len(SUBTITLE) - 1)
    return width, spacing


def sub_box(cx: float, top: float, size: float) -> tuple:
    width, _ = sub_metrics(size)
    return (cx - width / 2, top, cx + width / 2, top + size * 0.73)


# -- drawing -------------------------------------------------------------------------------------

def _defs() -> str:
    a, b, c = CHAOS
    return ('<defs><linearGradient id="chaos" x1="0" y1="0" x2="1" y2="0">'
            f'<stop offset="0" stop-color="{a}"/><stop offset="0.55" stop-color="{b}"/>'
            f'<stop offset="1" stop-color="{c}"/></linearGradient>'
            '<radialGradient id="glow" cx="0.5" cy="0.42" r="0.75">'
            '<stop offset="0" stop-color="#1f1b30"/><stop offset="1" stop-color="#0b0b11"/></radialGradient>'
            '</defs>')


def eink_glyph(x: float, y: float, w: float) -> str:
    """The E-Ink faceplate (top-left of the paper at x, y; paper width w)."""
    h = w * EINK_ASPECT
    s = w / 100.0                      # drawing units: the paper is 100 x 74
    ink = "#1c1c1c"
    faint = "#8a8a84"
    b = w * 0.03
    p = [f'<g transform="translate({x:.1f},{y:.1f})">',
         f'<rect x="{-b:.1f}" y="{-b:.1f}" width="{w + 2 * b:.1f}" height="{h + 2 * b:.1f}" rx="{w * 0.07:.1f}" fill="{BEZEL}"/>',
         f'<rect width="{w:.1f}" height="{h:.1f}" rx="{w * 0.045:.1f}" fill="{PAPER}"/>']

    def t(px, py, size, text, weight="normal", fill=ink, anchor="start", spacing=0.0):
        return (f'<text x="{px * s:.1f}" y="{py * s:.1f}" font-family="{FONT}" font-size="{size * s:.1f}" '
                f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}" '
                f'letter-spacing="{spacing * s:.2f}">{text}</text>')
    # header: date (left), battery (right)
    p.append(t(7, 11.5, 5.2, "SUN  NOV 15", "bold", faint, spacing=0.4))
    p.append(f'<rect x="{79 * s:.1f}" y="{6.5 * s:.1f}" width="{12 * s:.1f}" height="{6 * s:.1f}" rx="{1 * s:.1f}" '
             f'fill="none" stroke="{ink}" stroke-width="{1.2 * s:.1f}"/>')
    p.append(f'<rect x="{91.4 * s:.1f}" y="{8.3 * s:.1f}" width="{1.6 * s:.1f}" height="{2.4 * s:.1f}" fill="{ink}"/>')
    p.append(f'<rect x="{80.6 * s:.1f}" y="{8.1 * s:.1f}" width="{7.2 * s:.1f}" height="{2.8 * s:.1f}" fill="{ink}"/>')
    # clock
    # DejaVu Sans Bold: digits 0.696 em, colon 0.400 em -> "10:42" = 3.184 em; PM follows with a gap
    time_size = 21.5
    time_end = 6 + 3.184 * time_size
    p.append(t(6, 36, time_size, "10:42", "bold"))
    p.append(t(time_end + 3, 36, 6.5, "PM", "bold", faint))
    # two labelled bars
    for row, label, frac in ((44, "CPU", 0.34), (53, "GPU", 0.78)):
        p.append(t(7, row + 4.6, 4.8, label, "bold", faint))
        p.append(f'<rect x="{21 * s:.1f}" y="{row * s:.1f}" width="{72 * s:.1f}" height="{5 * s:.1f}" rx="{1 * s:.1f}" '
                 f'fill="none" stroke="{ink}" stroke-width="{1 * s:.1f}"/>')
        p.append(f'<rect x="{21 * s:.1f}" y="{row * s:.1f}" width="{72 * frac * s:.1f}" height="{5 * s:.1f}" '
                 f'rx="{1 * s:.1f}" fill="{ink}"/>')
    # graph strip
    pts = [(7, 69), (16, 66.5), (25, 67.5), (34, 63.5), (43, 65), (52, 62), (61, 64), (70, 61), (80, 63), (93, 61.5)]
    p.append('<polyline points="' + " ".join(f"{px * s:.1f},{py * s:.1f}" for px, py in pts) +
             f'" fill="none" stroke="{ink}" stroke-width="{1.4 * s:.1f}" stroke-linejoin="round" stroke-linecap="round"/>')
    p.append("</g>")
    return "".join(p)


def pixel_glyph(x: float, y: float, w: float) -> str:
    """The Pixel faceplate: dark LED matrix showing the dashboard heat bars."""
    cols, rows = 12, 10
    h = w * PIXEL_ASPECT
    b = w * 0.03
    pad = w * 0.07
    cell = (w - 2 * pad) / cols
    led = cell * 0.76
    p = [f'<g transform="translate({x:.1f},{y:.1f})">',
         f'<rect x="{-b:.1f}" y="{-b:.1f}" width="{w + 2 * b:.1f}" height="{h + 2 * b:.1f}" rx="{w * 0.08:.1f}" fill="{BEZEL}"/>',
         f'<rect width="{w:.1f}" height="{h:.1f}" rx="{w * 0.055:.1f}" fill="#06060a"/>']
    levels = (8, 6, 7, 4, 5, 3, 4, 6, 9, 7, 5, 3)
    cy0 = (h - rows * cell) / 2
    for cx in range(cols):
        for cy in range(rows):
            lit = (rows - cy) <= levels[cx]
            colour = HEAT[min(len(HEAT) - 1, int((rows - cy) / rows * len(HEAT)))] if lit else "#15151d"
            px = pad + cx * cell + (cell - led) / 2
            py = cy0 + cy * cell + (cell - led) / 2
            p.append(f'<rect x="{px:.1f}" y="{py:.1f}" width="{led:.1f}" height="{led:.1f}" rx="{led * 0.24:.1f}" '
                     f'fill="{colour}"/>')
    p.append("</g>")
    return "".join(p)


def wordmark(cx: float, top: float, size: float, *, rule: bool = True) -> str:
    """Spaced CHAOTIC (cap top at ``top``) with the jagged gradient rule under it."""
    width, spacing = word_metrics(size)
    base = top + size * 0.74
    # letter-spacing is also added after the last letter: shift by half of it to centre the ink
    out = [f'<text x="{cx + spacing / 2:.1f}" y="{base:.1f}" text-anchor="middle" font-family="{FONT}" '
           f'font-weight="bold" font-size="{size:.1f}" letter-spacing="{spacing:.1f}" fill="{INK}">{WORD}</text>']
    if rule:
        y = base + size * 0.33
        x0, x1 = cx - width / 2, cx + width / 2
        n = max(8, int(width / (size * 0.17)))
        step, amp = (x1 - x0) / n, size * 0.08
        pts = [(x0 + i * step, y + (amp if i % 2 else -amp) * (1.0 if (i // 3) % 2 else 0.45)) for i in range(n + 1)]
        out.append('<polyline points="' + " ".join(f"{px:.1f},{py:.1f}" for px, py in pts) +
                   f'" fill="none" stroke="url(#chaos)" stroke-width="{size * 0.05:.1f}" '
                   'stroke-linejoin="round" stroke-linecap="round"/>')
    return "".join(out)


def subtitle(cx: float, top: float, size: float) -> str:
    _w, spacing = sub_metrics(size)
    return (f'<text x="{cx + spacing / 2:.1f}" y="{top + size * 0.73:.1f}" text-anchor="middle" font-family="{FONT}" '
            f'font-size="{size:.1f}" letter-spacing="{spacing:.1f}" fill="{SUB}">{SUBTITLE}</text>')


def _doc(w: int, h: int, body: str, *, opaque: bool = True) -> str:
    bg = f'<rect width="{w}" height="{h}" fill="url(#glow)"/>' if opaque else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            f'{_defs()}{bg}{body}</svg>\n')


# -- layouts: each returns (svg, {name: box}) ---------------------------------------------------

def _title_height(size: float, ssize: float, gap: float) -> float:
    """Height of the title block: wordmark + rule, a gap, the SCREEN MANAGER line."""
    return size * 0.74 + size * 0.52 + gap + ssize * 0.73


def _title(cx: float, top: float, size: float, ssize: float, gap: float):
    stop = word_box(cx, top, size)[3] + gap
    return (wordmark(cx, top, size) + subtitle(cx, stop, ssize),
            {"word": word_box(cx, top, size), "sub": sub_box(cx, stop, ssize)})


def _cover(w=600, h=900):
    """Portrait capsule: Chaotic Screen Manager at the top, then the E-Ink, then the Pixel.
    Leftover height is shared evenly: top margin = gap = gap = bottom margin."""
    size, ssize, tgap = w * 0.13, w * 0.038, h * 0.035
    ew, pw = w * 0.60, w * 0.38
    title_h = _title_height(size, ssize, tgap)
    eink_h = ew * EINK_ASPECT + 2 * ew * 0.03
    pixel_h = pw * PIXEL_ASPECT + 2 * pw * 0.03
    space = (h - title_h - eink_h - pixel_h) / 4
    title_top = space
    ey = title_top + title_h + space + ew * 0.03
    py = ey + ew * EINK_ASPECT + ew * 0.03 + space + pw * 0.03
    title_svg, boxes = _title(w / 2, title_top, size, ssize, tgap)
    body = title_svg + eink_glyph((w - ew) / 2, ey, ew) + pixel_glyph((w - pw) / 2, py, pw)
    boxes.update(eink=eink_box((w - ew) / 2, ey, ew), pixel=pixel_box((w - pw) / 2, py, pw))
    return body, boxes


def _banner(w=920, h=430):
    """Wide capsule: Chaotic Screen Manager across the top, the two panels side by side below,
    bottoms aligned; leftover height shared evenly (margin = gap = margin)."""
    size, ssize, tgap = h * 0.13, h * 0.040, h * 0.035
    title_h = _title_height(size, ssize, tgap)
    ew = h * 0.50
    pw = ew * 0.62
    panel_h = ew * EINK_ASPECT + 2 * ew * 0.03
    space = (h - title_h - panel_h) / 3
    title_svg, boxes = _title(w / 2, space, size, ssize, tgap)
    gap = h * 0.08
    row_w = ew + gap + pw
    ex = (w - row_w) / 2
    base = space + title_h + space + ew * 0.03 + ew * EINK_ASPECT   # shared bottom line
    ey = base - ew * EINK_ASPECT
    px, py = ex + ew + gap, base - pw * PIXEL_ASPECT
    body = title_svg + eink_glyph(ex, ey, ew) + pixel_glyph(px, py, pw)
    boxes.update(eink=eink_box(ex, ey, ew), pixel=pixel_box(px, py, pw))
    return body, boxes


def _hero(w=1920, h=620):
    """No text and nothing on the left 55 %: Steam lays the logo there."""
    ew, pw, gap = h * 0.60, h * 0.40, h * 0.10
    eh, ph = ew * EINK_ASPECT, pw * PIXEL_ASPECT
    right = w * 0.955
    base = (h + eh) / 2
    px, py = right - pw, base - ph
    ex, ey = px - gap - ew, base - eh
    return eink_glyph(ex, ey, ew) + pixel_glyph(px, py, pw), {"eink": eink_box(ex, ey, ew),
                                                              "pixel": pixel_box(px, py, pw)}


def _logo(w=900, h=300):
    size = h * 0.36
    ssize = h * 0.085
    block = size * 0.74 + size * 0.52 + h * 0.07 + ssize * 0.73
    wtop = (h - block) / 2
    stop = word_box(w / 2, wtop, size)[3] + h * 0.07
    return wordmark(w / 2, wtop, size) + subtitle(w / 2, stop, ssize), {
        "word": word_box(w / 2, wtop, size), "sub": sub_box(w / 2, stop, ssize)}


def _icon(w=256, h=256):
    """E-Ink above Pixel, centred on a rounded tile (stacked fills a square best)."""
    ew, pw, gap = w * 0.62, w * 0.36, h * 0.06
    eh, ph = ew * EINK_ASPECT, pw * PIXEL_ASPECT
    top = (h - (eh + gap + ph)) / 2
    ex, ey = (w - ew) / 2, top
    px, py = (w - pw) / 2, top + eh + gap
    body = f'<rect width="{w}" height="{h}" rx="{w * 0.2:.1f}" fill="{BG}"/>'
    return body + eink_glyph(ex, ey, ew) + pixel_glyph(px, py, pw), {"eink": eink_box(ex, ey, ew),
                                                                      "pixel": pixel_box(px, py, pw)}


_LAYOUTS = {"p": _cover, "": _banner, "_hero": _hero, "_logo": _logo, "_icon": _icon}


def layout_boxes(suffix: str) -> dict:
    w, h, _o = SIZES[suffix]
    return _LAYOUTS[suffix](w, h)[1]


def cover(w=600, h=900): return _doc(w, h, _cover(w, h)[0])
def banner(w=920, h=430): return _doc(w, h, _banner(w, h)[0])
def hero(w=1920, h=620): return _doc(w, h, _hero(w, h)[0])
def logo(w=900, h=300): return _doc(w, h, _logo(w, h)[0], opaque=False)
def icon(w=256, h=256): return _doc(w, h, _icon(w, h)[0], opaque=False)


def render_all() -> dict[str, tuple[int, int, str]]:
    """suffix -> (width, height, svg) for Steam's grid folder."""
    makers = {"p": cover, "": banner, "_hero": hero, "_logo": logo, "_icon": icon}
    return {suffix: (w, h, makers[suffix](w, h)) for suffix, (w, h, _o) in SIZES.items()}
