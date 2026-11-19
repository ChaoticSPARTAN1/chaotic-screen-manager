# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""64x54 RGB canvas with the drawing primitives every screen needs."""

from __future__ import annotations

from typing import Iterable, Sequence

WIDTH = 64
HEIGHT = 54
FRAME_BYTES = WIDTH * HEIGHT * 3

Color = tuple[int, int, int]
BLACK: Color = (0, 0, 0)
WHITE: Color = (255, 255, 255)


def parse_color(value, default: Color = WHITE) -> Color:
    """Accept '#rrggbb', '#rgb', 'rrggbb', [r,g,b] or (r,g,b)."""
    if value is None:
        return default
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return tuple(max(0, min(255, int(c))) for c in value)  # type: ignore[return-value]
    if isinstance(value, str):
        s = value.strip().lstrip("#")
        if len(s) == 3:
            s = "".join(ch * 2 for ch in s)
        if len(s) == 6:
            try:
                return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
            except ValueError:
                pass
    raise ValueError(f"invalid color {value!r}")


def scale_color(c: Color, f: float) -> Color:
    return (max(0, min(255, int(c[0] * f))), max(0, min(255, int(c[1] * f))), max(0, min(255, int(c[2] * f))))


class Canvas:
    __slots__ = ("w", "h", "buf")

    def __init__(self, w: int = WIDTH, h: int = HEIGHT, fill: Color = BLACK, buf: bytearray | None = None) -> None:
        self.w, self.h = w, h
        if buf is not None:
            if len(buf) != w * h * 3:
                raise ValueError(f"buffer is {len(buf)} bytes, expected {w * h * 3}")
            self.buf = bytearray(buf)
        else:
            self.buf = bytearray(bytes(fill) * (w * h))

    # -- construction / export ----------------------------------------------------
    @classmethod
    def from_rgb(cls, data: bytes, w: int = WIDTH, h: int = HEIGHT) -> "Canvas":
        return cls(w, h, buf=bytearray(data))

    def copy(self) -> "Canvas":
        return Canvas(self.w, self.h, buf=self.buf)

    def to_bytes(self) -> bytes:
        return bytes(self.buf)

    def __eq__(self, other) -> bool:
        return isinstance(other, Canvas) and self.w == other.w and self.h == other.h and self.buf == other.buf

    # -- pixels ---------------------------------------------------------------------
    def get(self, x: int, y: int) -> Color:
        i = (y * self.w + x) * 3
        b = self.buf
        return (b[i], b[i + 1], b[i + 2])

    def pixel(self, x: int, y: int, c: Color) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            self.buf[i] = c[0]
            self.buf[i + 1] = c[1]
            self.buf[i + 2] = c[2]

    def clear(self, c: Color = BLACK) -> None:
        self.buf[:] = bytes(c) * (self.w * self.h)

    def rect(self, x: int, y: int, w: int, h: int, c: Color, fill: bool = True) -> None:
        if w <= 0 or h <= 0:
            return
        if not fill:
            self.hline(x, y, w, c)
            self.hline(x, y + h - 1, w, c)
            self.vline(x, y, h, c)
            self.vline(x + w - 1, y, h, c)
            return
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.w, x + w), min(self.h, y + h)
        if x0 >= x1 or y0 >= y1:
            return
        row = bytes(c) * (x1 - x0)
        for yy in range(y0, y1):
            i = (yy * self.w + x0) * 3
            self.buf[i : i + len(row)] = row

    def hline(self, x: int, y: int, w: int, c: Color) -> None:
        self.rect(x, y, w, 1, c)

    def vline(self, x: int, y: int, h: int, c: Color) -> None:
        self.rect(x, y, 1, h, c)

    def line(self, x0: int, y0: int, x1: int, y1: int, c: Color) -> None:
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        while True:
            self.pixel(x0, y0, c)
            if x0 == x1 and y0 == y1:
                return
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def blit(self, src: "Canvas", x: int, y: int, key: Color | None = None) -> None:
        """Copy ``src`` at (x, y); pixels equal to ``key`` are transparent."""
        for sy in range(src.h):
            ty = y + sy
            if not 0 <= ty < self.h:
                continue
            for sx in range(src.w):
                tx = x + sx
                if not 0 <= tx < self.w:
                    continue
                c = src.get(sx, sy)
                if key is not None and c == key:
                    continue
                self.pixel(tx, ty, c)

    def bitmap(self, rows: Sequence[str], x: int, y: int, palette: dict[str, Color], scale: int = 1) -> None:
        """Draw a character-art bitmap; '.' and ' ' are transparent."""
        for ry, row in enumerate(rows):
            for rx, ch in enumerate(row):
                if ch in ". ":
                    continue
                c = palette.get(ch)
                if c is None:
                    continue
                if scale == 1:
                    self.pixel(x + rx, y + ry, c)
                else:
                    self.rect(x + rx * scale, y + ry * scale, scale, scale, c)

    # -- text -----------------------------------------------------------------------
    def text(self, font, x: int, y: int, text: str, c: Color = WHITE, align: str = "left",
             max_width: int | None = None, scale: int = 1) -> int:
        """Draw text; returns the drawn width. ``align`` is relative to x (center/right)."""
        text = font.fold(text)
        if max_width is not None:
            text = font.elide(text, max_width // scale)
        w = font.measure(text) * scale
        if align == "center":
            x -= w // 2
        elif align == "right":
            x -= w
        cx = x
        for ch in text:
            g = font.glyph(ch)
            for ry, bits in enumerate(g.rows):
                for rx in range(g.width):
                    if bits >> (g.width - 1 - rx) & 1:
                        if scale == 1:
                            self.pixel(cx + rx, y + ry, c)
                        else:
                            self.rect(cx + rx * scale, y + ry * scale, scale, scale, c)
            cx += (g.width + font.spacing) * scale
        return w

    # -- analysis -------------------------------------------------------------------
    def mean_channel(self) -> float:
        return sum(self.buf) / len(self.buf) if self.buf else 0.0

    def scale_to_mean(self, target: float) -> bool:
        """Scale all channels so the mean is at most ``target``. Returns True if changed."""
        mean = self.mean_channel()
        if mean <= target or mean <= 0:
            return False
        f = target / mean
        self.buf[:] = bytes(int(v * f) for v in self.buf)
        return True

    def nonbackground_in(self, x: int, y: int, w: int, h: int, bg: Color = BLACK) -> bool:
        for yy in range(max(0, y), min(self.h, y + h)):
            for xx in range(max(0, x), min(self.w, x + w)):
                if self.get(xx, yy) != bg:
                    return True
        return False

    def diff_rect(self, other: "Canvas") -> tuple[int, int, int, int] | None:
        """Smallest rectangle (x, y, w, h) where self differs from other, or None."""
        minx = miny = 10**9
        maxx = maxy = -1
        w = self.w
        a, b = self.buf, other.buf
        for y in range(self.h):
            row = y * w * 3
            if a[row : row + w * 3] == b[row : row + w * 3]:
                continue
            for x in range(w):
                i = row + x * 3
                if a[i : i + 3] != b[i : i + 3]:
                    minx, maxx = min(minx, x), max(maxx, x)
                    miny, maxy = min(miny, y), max(maxy, y)
        if maxx < 0:
            return None
        return (minx, miny, maxx - minx + 1, maxy - miny + 1)

    def crop(self, x: int, y: int, w: int, h: int) -> "Canvas":
        out = Canvas(w, h)
        for yy in range(h):
            si = ((y + yy) * self.w + x) * 3
            out.buf[yy * w * 3 : (yy + 1) * w * 3] = self.buf[si : si + w * 3]
        return out

    def scaled(self, factor: int) -> "Canvas":
        out = Canvas(self.w * factor, self.h * factor)
        for y in range(self.h):
            row = bytearray()
            for x in range(self.w):
                row += bytes(self.get(x, y)) * factor
            for k in range(factor):
                yy = y * factor + k
                out.buf[yy * out.w * 3 : (yy + 1) * out.w * 3] = row
        return out


def colors_in(frames: Iterable[Canvas]) -> set[Color]:
    seen: set[Color] = set()
    for f in frames:
        b = f.buf
        seen.update(zip(b[0::3], b[1::3], b[2::3]))   # C-speed triplet scan
        if len(seen) > 256:
            return seen
    return seen
