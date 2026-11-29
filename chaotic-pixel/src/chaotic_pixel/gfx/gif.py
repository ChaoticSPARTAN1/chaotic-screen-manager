# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""GIF89a encoder and decoder (standard library only).

Encoder: global palette, per-frame delay, NETSCAPE loop extension, optional
partial frames (minimal changed rectangle, disposal "do not dispose").
Decoder: full GIF89a/87a with local palettes, interlace, transparency and the
three disposal methods; used by the virtual panel, tests and the asset pipeline.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Sequence

from .canvas import Canvas, Color


# --------------------------------------------------------------------------- LZW
def lzw_encode(indices: bytes | bytearray, min_code_size: int, *, fixed_width: bool = False,
               literal_row_width: int = 0) -> bytes:
    clear = 1 << min_code_size
    eoi = clear + 1
    out = bytearray()
    bit_buf = 0
    bit_len = 0
    code_size = min_code_size + 1

    def emit(code: int) -> None:
        nonlocal bit_buf, bit_len
        bit_buf |= code << bit_len
        bit_len += code_size
        while bit_len >= 8:
            out.append(bit_buf & 0xFF)
            bit_buf >>= 8
            bit_len -= 8

    if literal_row_width:
        # Keep each scanline independent. Clear before the decoder can widen,
        # and emit only palette indices, so a pixel never depends on an earlier row.
        group = clear - 2
        for start in range(0, len(indices), literal_row_width):
            row = indices[start:start + literal_row_width]
            for pos in range(0, len(row), group):
                emit(clear)
                for pixel in row[pos:pos + group]:
                    emit(pixel)
        emit(eoi)
        if bit_len:
            out.append(bit_buf & 0xFF)
        return bytes(out)

    table: dict[tuple[int, int], int] = {}
    # Leave room for the final decoder insertion before CLEAR or EOI.
    table_limit = (1 << code_size) - 1 if fixed_width else 4096
    next_code = eoi + 1
    emit(clear)
    if not indices:
        emit(eoi)
        if bit_len:
            out.append(bit_buf & 0xFF)
        return bytes(out)
    prefix = indices[0]
    for k in indices[1:]:
        key = (prefix, k)
        code = table.get(key)
        if code is not None:
            prefix = code
            continue
        emit(prefix)
        if next_code < table_limit:
            table[key] = next_code
            next_code += 1
            if next_code > (1 << code_size) and code_size < 12:
                code_size += 1
        else:
            emit(clear)
            table.clear()
            next_code = eoi + 1
            code_size = min_code_size + 1
        prefix = k
    emit(prefix)
    # The decoder adds one more table entry when it reads the final code; if
    # that entry reaches the next size boundary the EOI is read one bit wider.
    if next_code == (1 << code_size) and code_size < 12:
        code_size += 1
    emit(eoi)
    if bit_len:
        out.append(bit_buf & 0xFF)
    return bytes(out)


def lzw_decode(data: bytes, min_code_size: int, expected: int | None = None) -> bytearray:
    clear = 1 << min_code_size
    eoi = clear + 1
    code_size = min_code_size + 1
    dict_size = eoi + 1
    table: list[bytes] = [bytes([i]) for i in range(clear)] + [b"", b""]
    out = bytearray()
    prev: bytes | None = None
    bit_buf = 0
    bit_len = 0
    pos = 0
    n = len(data)
    while True:
        while bit_len < code_size and pos < n:
            bit_buf |= data[pos] << bit_len
            bit_len += 8
            pos += 1
        if bit_len < code_size:
            break
        code = bit_buf & ((1 << code_size) - 1)
        bit_buf >>= code_size
        bit_len -= code_size
        if code == clear:
            code_size = min_code_size + 1
            dict_size = eoi + 1
            del table[eoi + 1 :]
            prev = None
            continue
        if code == eoi:
            break
        if code < dict_size:
            entry = table[code]
            if prev is not None and dict_size < 4096:
                table.append(prev + entry[:1])
                dict_size += 1
        elif prev is not None and code == dict_size:
            entry = prev + prev[:1]
            if dict_size < 4096:
                table.append(entry)
                dict_size += 1
        else:
            raise ValueError(f"invalid LZW code {code}")
        out += entry
        prev = entry
        if dict_size >= (1 << code_size) and code_size < 12:
            code_size += 1
        if expected is not None and len(out) >= expected:
            break
    return out


# --------------------------------------------------------------------------- encoder
@dataclass
class GifFrame:
    canvas: Canvas
    delay_ms: int = 1000


def _palette_bits(n: int) -> int:
    bits = 1
    while (1 << bits) < max(2, n):
        bits += 1
    return bits


def _sub_blocks(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 255):
        chunk = data[i : i + 255]
        out.append(len(chunk))
        out += chunk
    out.append(0)
    return bytes(out)


def encode_gif(frames: Sequence[GifFrame], palette: Sequence[Color], *, loop: bool = True,
               partial: bool = True, fixed_width: bool = False) -> bytes:
    """Encode frames whose pixels all occur in ``palette`` (<= 256 colours)."""
    if not frames:
        raise ValueError("no frames")
    if len(palette) > 256:
        raise ValueError("palette larger than 256")
    w, h = frames[0].canvas.w, frames[0].canvas.h
    bits = _palette_bits(len(palette))
    size = 1 << bits
    lut = {tuple(c): i for i, c in enumerate(palette)}
    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", w, h, 0x80 | ((bits - 1) << 4) | (bits - 1), 0, 0)
    pal = bytearray()
    for c in palette:
        pal += bytes(c)
    pal += b"\x00" * (3 * (size - len(palette)))
    out += pal
    if loop and len(frames) > 1:
        out += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00"
    prev: Canvas | None = None
    min_code = 8 if fixed_width else max(2, bits)
    for f in frames:
        c = f.canvas
        if (c.w, c.h) != (w, h):
            raise ValueError("frame size mismatch")
        rect = (0, 0, w, h)
        if partial and prev is not None:
            d = c.diff_rect(prev)
            rect = d if d is not None else (0, 0, 1, 1)
        x, y, rw, rh = rect
        delay_cs = max(2, int(round(f.delay_ms / 10))) if len(frames) > 1 else 0
        # Graphic Control Extension: disposal 1 = do not dispose
        out += b"\x21\xF9\x04" + bytes([1 << 2]) + struct.pack("<H", delay_cs) + b"\x00\x00"
        out += b"\x2C" + struct.pack("<HHHHB", x, y, rw, rh, 0)
        idx = bytearray()
        buf = c.buf
        for yy in range(y, y + rh):
            row = buf[(yy * w + x) * 3:(yy * w + x + rw) * 3]
            try:
                idx += bytes(lut[px] for px in zip(row[0::3], row[1::3], row[2::3]))
            except KeyError as exc:
                raise ValueError(f"pixel colour {exc.args[0]} not in palette") from None
        out.append(min_code)
        out += _sub_blocks(lzw_encode(idx, min_code, fixed_width=fixed_width))
        prev = c
    out.append(0x3B)
    return bytes(out)


def encode_panel_still(canvas: Canvas) -> bytes:
    """A standalone dashboard still with a global palette and literal scanlines."""
    pixels = list(zip(canvas.buf[::3], canvas.buf[1::3], canvas.buf[2::3]))
    palette = list(dict.fromkeys(pixels))
    if len(palette) > 256:
        raise ValueError("panel still requires a quantized canvas")
    bits = max(2, _palette_bits(len(palette)))
    lut = {color: i for i, color in enumerate(palette)}
    indices = bytes(lut[color] for color in pixels)
    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", canvas.w, canvas.h, 0xA0 | (bits - 1), 0, 0)
    for color in palette:
        out.extend(color)
    out += bytes(3 * ((1 << bits) - len(palette)))
    out += b"," + struct.pack("<HHHHBB", 0, 0, canvas.w, canvas.h, 0, bits)
    out += _sub_blocks(lzw_encode(indices, bits, literal_row_width=canvas.w))
    out.append(0x3B)
    return bytes(out)


def repaint_variant(data: bytes) -> bytes:
    """Give our opaque GIF a different wire checksum without changing any pixels or its size."""
    palette_end = 13 + 3 * (2 << (data[10] & 7))
    if data[palette_end] == 0x2C:
        # A plain still starts with its image descriptor. The source color
        # resolution hint is independent of palette size and pixel indices.
        return data[:10] + bytes([data[10] ^ 0x10]) + data[11:]
    # Our encoder writes a global palette, optionally a loop extension, then a GCE
    # with transparency disabled. Its transparent-color index is ignored by GIF decoders.
    index = data.index(b"\x21\xf9\x04\x04", palette_end) + 6
    return data[:index] + b"\x01" + data[index + 1:]


# --------------------------------------------------------------------------- decoder
@dataclass
class DecodedFrame:
    canvas: Canvas
    delay_ms: int
    rect: tuple[int, int, int, int]
    disposal: int
    local_palette: bool


@dataclass
class DecodedGif:
    width: int
    height: int
    frames: list[DecodedFrame] = field(default_factory=list)
    palette_size: int = 0
    loop: bool = False

    @property
    def partial_frames(self) -> int:
        return sum(1 for f in self.frames if f.rect != (0, 0, self.width, self.height))


def _read_sub_blocks(data: bytes, pos: int) -> tuple[bytes, int]:
    out = bytearray()
    while True:
        if pos >= len(data):
            raise ValueError("truncated GIF sub-block")
        n = data[pos]
        pos += 1
        if n == 0:
            return bytes(out), pos
        out += data[pos : pos + n]
        pos += n


def _read_palette(data: bytes, pos: int, n: int) -> tuple[list[Color], int]:
    pal = [(data[pos + i * 3], data[pos + i * 3 + 1], data[pos + i * 3 + 2]) for i in range(n)]
    return pal, pos + 3 * n


def decode_gif(data: bytes, max_frames: int = 1024) -> DecodedGif:
    if data[:6] not in (b"GIF89a", b"GIF87a"):
        raise ValueError("not a GIF")
    w, h, flags, bg_index, _aspect = struct.unpack("<HHBBB", data[6:13])
    pos = 13
    gct: list[Color] = []
    if flags & 0x80:
        gct, pos = _read_palette(data, pos, 1 << ((flags & 7) + 1))
    result = DecodedGif(w, h, palette_size=len(gct))
    bg: Color = gct[bg_index] if gct and bg_index < len(gct) else (0, 0, 0)
    screen = Canvas(w, h, fill=(0, 0, 0))
    gce_delay, gce_disposal, gce_transparent = 0, 0, None
    while pos < len(data):
        block = data[pos]
        pos += 1
        if block == 0x3B:
            break
        if block == 0x21:
            label = data[pos]
            pos += 1
            body, pos = _read_sub_blocks(data, pos)
            if label == 0xF9 and len(body) >= 4:
                packed = body[0]
                gce_disposal = (packed >> 2) & 7
                gce_delay = struct.unpack("<H", body[1:3])[0] * 10
                gce_transparent = body[3] if packed & 1 else None
            elif label == 0xFF and body.startswith(b"NETSCAPE2.0"):
                result.loop = True
            continue
        if block != 0x2C:
            raise ValueError(f"unexpected GIF block 0x{block:02x}")
        x, y, fw, fh, fflags = struct.unpack("<HHHHB", data[pos : pos + 9])
        pos += 9
        pal = gct
        local = bool(fflags & 0x80)
        if local:
            pal, pos = _read_palette(data, pos, 1 << ((fflags & 7) + 1))
        interlaced = bool(fflags & 0x40)
        min_code = data[pos]
        pos += 1
        lzw, pos = _read_sub_blocks(data, pos)
        idx = lzw_decode(lzw, min_code, fw * fh)
        if len(idx) < fw * fh:
            idx += bytes(fw * fh - len(idx))
        rows = list(range(fh))
        if interlaced:
            rows = list(range(0, fh, 8)) + list(range(4, fh, 8)) + list(range(2, fh, 4)) + list(range(1, fh, 2))
        before = screen.copy()
        k = 0
        for ry in rows:
            for rx in range(fw):
                ci = idx[k]
                k += 1
                if gce_transparent is not None and ci == gce_transparent:
                    continue
                if ci < len(pal):
                    screen.pixel(x + rx, y + ry, pal[ci])
        result.frames.append(DecodedFrame(screen.copy(), gce_delay, (x, y, fw, fh), gce_disposal, local))
        if gce_disposal == 2:
            screen.rect(x, y, fw, fh, bg)
        elif gce_disposal == 3:
            screen = before
        gce_delay, gce_disposal, gce_transparent = 0, 0, None
        if len(result.frames) >= max_frames:
            break
    return result
