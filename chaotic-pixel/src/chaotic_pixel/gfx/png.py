# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""PNG writer (RGB8) and decoder (8-bit grey/RGB/palette/grey+alpha/RGBA, non-interlaced).

The decoder reads untrusted files (imports, album photos, thumbnails), so it never trusts the
header: images above ``MAX_PIXELS`` are refused before anything is allocated, the image data is
inflated with a bound of exactly the expected size (a tiny "zip bomb" cannot balloon), and every
malformed-file error is a ``ValueError``.
"""

from __future__ import annotations

import struct
import zlib

from .canvas import Canvas


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def encode_png(canvas: Canvas, scale: int = 1) -> bytes:
    c = canvas.scaled(scale) if scale > 1 else canvas
    raw = bytearray()
    stride = c.w * 3
    for y in range(c.h):
        raw.append(0)
        raw += c.buf[y * stride : (y + 1) * stride]
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", c.w, c.h, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


MAX_SIDE = 4096
MAX_PIXELS = MAX_SIDE * MAX_SIDE


def decode_png(data: bytes, background=(0, 0, 0)) -> Canvas:
    """Decode a PNG; raises ValueError for anything malformed, unsupported or too large."""
    try:
        return _decode(data, background)
    except ValueError:
        raise
    except (struct.error, KeyError, IndexError, zlib.error, TypeError, OverflowError) as exc:
        raise ValueError(f"malformed PNG ({type(exc).__name__}: {exc})") from None


def _decode(data: bytes, background) -> Canvas:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos = 8
    idat = bytearray()
    palette: list[tuple[int, int, int]] = []
    trns = b""
    w = h = depth = ctype = interlace = 0
    while pos < len(data):
        n = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + n]
        if len(body) != n:
            raise ValueError("truncated PNG chunk")
        pos += 12 + n
        if tag == b"IHDR":
            w, h, depth, ctype, _comp, _filt, interlace = struct.unpack(">IIBBBBB", body)
            if w <= 0 or h <= 0:
                raise ValueError("PNG has no pixels")
            if w > MAX_SIDE * 4 or h > MAX_SIDE * 4 or w * h > MAX_PIXELS:
                raise ValueError(f"PNG {w}x{h} is too large (at most {MAX_PIXELS} pixels)")
        elif tag == b"PLTE":
            palette = [(body[i], body[i + 1], body[i + 2]) for i in range(0, len(body) - 2, 3)]
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            break
    if not w:
        raise ValueError("PNG without IHDR")
    if interlace:
        raise ValueError("interlaced PNG not supported (use ffmpeg)")
    if depth != 8 and not (ctype == 3 and depth in (1, 2, 4)):
        raise ValueError(f"PNG bit depth {depth} not supported (use ffmpeg)")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    if ctype == 3:
        bpp = 1
        stride = (w * depth + 7) // 8
    else:
        bpp = channels
        stride = w * channels
    expected = h * (stride + 1)
    inflater = zlib.decompressobj()
    raw = inflater.decompress(bytes(idat), expected + 1)
    if len(raw) > expected or inflater.unconsumed_tail:
        raise ValueError("PNG image data is larger than its header says")
    if len(raw) < expected:
        raise ValueError("PNG image data is truncated")
    out = Canvas(w, h)
    prev = bytearray(stride)
    p = 0
    bg = background
    for y in range(h):
        ftype = raw[p]
        p += 1
        line = bytearray(raw[p : p + stride])
        p += stride
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ftype == 1:
                line[i] = (line[i] + a) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + b) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                line[i] = (line[i] + _paeth(a, b, c)) & 0xFF
        prev = line
        for x in range(w):
            if ctype == 3:
                if depth == 8:
                    idx = line[x]
                else:
                    per = 8 // depth
                    byte = line[x // per]
                    shift = 8 - depth * (x % per + 1)
                    idx = (byte >> shift) & ((1 << depth) - 1)
                r, g, bl = palette[idx] if idx < len(palette) else (0, 0, 0)
                alpha = trns[idx] if idx < len(trns) else 255
            elif ctype == 0:
                r = g = bl = line[x]
                alpha = 255
            elif ctype == 4:
                r = g = bl = line[x * 2]
                alpha = line[x * 2 + 1]
            elif ctype == 2:
                r, g, bl = line[x * 3], line[x * 3 + 1], line[x * 3 + 2]
                alpha = 255
            else:
                r, g, bl, alpha = line[x * 4], line[x * 4 + 1], line[x * 4 + 2], line[x * 4 + 3]
            if alpha < 255:
                r = (r * alpha + bg[0] * (255 - alpha)) // 255
                g = (g * alpha + bg[1] * (255 - alpha)) // 255
                bl = (bl * alpha + bg[2] * (255 - alpha)) // 255
            out.pixel(x, y, (r, g, bl))
    return out
