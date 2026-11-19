# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Exception: the Claude Code / Codex logo pixel art in this file (_CRAB_BLOCKS, CLAUDE_ICON, CODEX_ICON)
# belongs to Anthropic / OpenAI and is not covered by the GPL or the additional terms (NOTICE.md).
"""Frame helpers: the 38,880-byte panel format <-> Pillow images, capture to disk, and
the agent badge overlay (Design rule: a small badge, never a screen takeover).

Panel format: 648x480, 1 bit per pixel, MSB first, bit set = white.  That is exactly
Pillow's raw packing for mode ``"1"``, so conversion is a single ``frombytes``.
Requires Pillow (daemon/app roles only).
"""
from __future__ import annotations

import hashlib
import io
import time
from pathlib import Path
from typing import Optional

from . import fonts, paths
from .fsutil import atomic_write_bytes, atomic_write_json

WIDTH, HEIGHT = 648, 480
FRAME_BYTES = WIDTH * HEIGHT // 8

BADGE_STATES = ("working", "needs_input", "done")
BADGE_LABELS = {"working": "WORKING", "needs_input": "WAITING", "done": "DONE"}
BADGE_POSITIONS = ("status", "top-left", "top-right", "bottom-left", "bottom-right")

# Status row: upstream draws the battery icon at x 588-626, y 22-39 on every screen.
# Measured on all built-in screens (2026-11-14): x 458-584 of that row is always free
# (the calendar title ends at x 453).  The compact badge lives there; the brand mark
# sits in the strip above all content: glyph bottoms at y 13 (the calendar title
# starts at y 16; the bezel hides only rows 0-1 on the test unit).
STATUS_SLOT = (458, 21, 582, 39)       # left, top, right, bottom (inclusive-ish)
BRAND_ORIGIN = (14, 13)   # left x, glyph-bottom y
BRAND_TEXT = "CHAOTIC"

# Agent logos for the status pill (1-bit; '#' = ink).
# Claude: the crab from Claude Code's own block-art banner, 1 px wide x 2 px tall per
# quarter-block (terminal cells are ~1:2), i.e. pixel-exact.
_CRAB_BLOCKS = ["..############..", "..##.######.##..", "################", "..############..",
                "...#.#....#.#..."]
CLAUDE_ICON = [row for row in _CRAB_BLOCKS for _ in (0, 1)]
# Codex: the cloud logo with ">_" knocked out (from a reference image).
CODEX_ICON = ["....#####.....",
              "..##########..",
              ".############.",
              "###.##########",
              "###..#########",
              "####..########",
              "####..########",
              "###..#########",
              "###.###....###",
              ".############.",
              "..##########..",
              "....#####....."]
AGENT_ICONS = {"claude": CLAUDE_ICON, "codex": CODEX_ICON}


def to_image(data: bytes):
    from PIL import Image
    if len(data) != FRAME_BYTES:
        raise ValueError(f"frame must be {FRAME_BYTES} bytes, got {len(data)}")
    return Image.frombytes("1", (WIDTH, HEIGHT), bytes(data))


def from_image(image) -> bytes:
    if image.size != (WIDTH, HEIGHT) or image.mode != "1":
        raise ValueError("expected a 648x480 mode-1 image")
    return image.tobytes()


def png_bytes(data: bytes) -> bytes:
    buffer = io.BytesIO()
    to_image(data).save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def is_blank(data: bytes) -> bool:
    return data.count(0xFF) == len(data) or data.count(0x00) == len(data)


def capture(data: bytes, meta: dict, *, png: Path | None = None, meta_path: Path | None = None) -> dict:
    """Write the frame as PNG + JSON sidecar atomically; returns the sidecar content."""
    png = png or paths.last_frame_png()
    meta_path = meta_path or paths.last_frame_meta()
    encoded = png_bytes(data)
    record = {**meta, "sha256": hashlib.sha256(data).hexdigest(), "captured_at": time.time(),
              "path": str(png), "width": WIDTH, "height": HEIGHT}
    atomic_write_bytes(png, encoded)
    atomic_write_json(meta_path, record)
    return record


# -- badge ---------------------------------------------------------------------------

def _font(size: int, bold: bool = True):
    from PIL import ImageFont
    name = fonts.DEJAVU_BOLD if bold else fonts.DEJAVU
    for candidate in [str(fonts.font_dir() / name), *(f"{b}/{name}" for b in fonts.SYSTEM_DEJAVU)]:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _crisp_text(image, xy, text: str, font, *, fill: int, anchor: str = "la", threshold: int = 140):
    """Draw small text legibly on a mode-1 image.

    Pillow's direct mode-1 text rendering drops anti-aliasing and mangles spacing at
    9-11 px ("CL AUDE").  Render with the font's own layout/kerning into an L-mode
    mask, then threshold it onto the 1-bit image.  Returns the text bbox.
    """
    from PIL import Image, ImageDraw
    probe = ImageDraw.Draw(image)
    left, top, right, bottom = probe.textbbox(xy, text, font=font, anchor=anchor)
    pad = 2
    w, h = right - left + 2 * pad, bottom - top + 2 * pad
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).text((xy[0] - left + pad, xy[1] - top + pad), text, fill=255, font=font, anchor=anchor)
    mask = mask.point(lambda v: 255 if v >= threshold else 0, mode="1")
    image.paste(fill, (left - pad, top - pad), mask)
    return left, top, right, bottom


def badge_box(position: str, width: int, height: int, margin: int = 10) -> tuple[int, int, int, int]:
    position = position if position in BADGE_POSITIONS and position != "status" else "bottom-right"
    left = margin if position.endswith("left") else WIDTH - margin - width
    top = margin if position.startswith("top") else HEIGHT - margin - height
    return left, top, left + width, top + height


def draw_status_badge(image, state: str, *, provider: str = ""):
    """Compact pill in the status row, right-aligned against the battery icon:
    [agent logo] WORKING | WAITING | DONE.  Unknown providers fall back to their name.

    Fixed geometry, so drawing it twice gives identical pixels (frames are decorated at
    render time and again on send).  WAITING is drawn inverted so it reads at a glance.
    """
    from PIL import ImageDraw
    if state not in BADGE_STATES:
        return image
    key = (provider or "").strip().lower()
    icon = AGENT_ICONS.get(key)
    label = BADGE_LABELS[state]
    text = label if icon else f"{key.upper()[:8]} {label}".strip()
    draw = ImageDraw.Draw(image)
    left_limit, top, right, bottom = STATUS_SLOT
    icon_w = len(icon[0]) + 5 if icon else 0
    room = right - left_limit
    font = None
    for size in (11, 10, 9):
        font = _font(size)
        if icon_w + draw.textlength(text, font=font) + 18 <= room:
            break
    who = key.upper()[:8]
    while not icon and who and draw.textlength(text, font=font) + 18 > room:   # never overflow
        who = who[:-1]
        text = f"{who} {label}".strip()
    width = icon_w + int(draw.textlength(text, font=font)) + 18
    box = (right - width, top, right, bottom)
    inverted = state == "needs_input"
    ink, paper = (1, 0) if inverted else (0, 1)
    draw.rounded_rectangle(box, radius=(bottom - top) // 2, fill=paper, outline=0, width=2)
    x = box[0] + 9
    if icon:
        iy = top + (bottom - top + 1 - len(icon)) // 2
        for dy, row in enumerate(icon):
            for dx, ch in enumerate(row):
                if ch == "#":
                    image.putpixel((x + dx, iy + dy), ink)
        x += icon_w
    _crisp_text(image, (x, (top + bottom) // 2 + 1), text, font, fill=ink, anchor="lm")
    return image


def draw_brand(image):
    """Small, unobtrusive "CHAOTIC" mark top-left."""
    x, bottom = BRAND_ORIGIN
    _crisp_text(image, (x, bottom), BRAND_TEXT, _font(10), fill=0, anchor="ls")   # caps sit on y=bottom
    return image


def draw_badge(image, state: str, *, provider: str = "", position: str = "status"):
    """Draw the badge onto a mode-1 image in place; returns the image."""
    from PIL import ImageDraw
    if state not in BADGE_STATES:
        return image
    if position not in BADGE_POSITIONS or position == "status":
        return draw_status_badge(image, state, provider=provider)
    label = BADGE_LABELS[state]
    who = (provider or "").strip().upper()[:8]
    text = f"{who} {label}".strip()
    font = _font(17)
    draw = ImageDraw.Draw(image)
    text_w = int(draw.textlength(text, font=font))
    icon_w = 22
    width, height = text_w + icon_w + 26, 34
    box = badge_box(position, width, height)
    draw.rounded_rectangle(box, radius=10, fill=1, outline=0, width=3)
    cx, cy = box[0] + 8 + icon_w // 2, (box[1] + box[3]) // 2
    if state == "working":        # three dots
        for dx in (-7, 0, 7):
            draw.ellipse((cx + dx - 3, cy - 3, cx + dx + 3, cy + 3), fill=0)
    elif state == "needs_input":  # exclamation in a solid circle
        draw.ellipse((cx - 10, cy - 10, cx + 10, cy + 10), fill=0)
        draw.rectangle((cx - 2, cy - 6, cx + 2, cy + 2), fill=1)
        draw.rectangle((cx - 2, cy + 4, cx + 2, cy + 7), fill=1)
    else:                         # check mark
        draw.line((cx - 8, cy, cx - 2, cy + 6, cx + 9, cy - 7), fill=0, width=4)
    draw.text((box[0] + icon_w + 16, cy), text, fill=0, font=font, anchor="lm")
    return image


def overlay_badge(data: bytes, state: Optional[str], *, provider: str = "", position: str = "status") -> bytes:
    if not state or state not in BADGE_STATES or len(data) != FRAME_BYTES:
        return data
    return from_image(draw_badge(to_image(data), state, provider=provider, position=position))


def decorate(data: bytes, *, brand: bool, state: Optional[str], provider: str = "",
             position: str = "status") -> bytes:
    """Brand mark + agent badge in one decode/encode.  Idempotent (fixed geometry)."""
    badge = bool(state) and state in BADGE_STATES
    if len(data) != FRAME_BYTES or not (brand or badge):
        return data
    image = to_image(data)
    if brand:
        draw_brand(image)
    if badge:
        draw_badge(image, state, provider=provider, position=position)
    return from_image(image)
