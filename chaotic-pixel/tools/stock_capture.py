#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Turn an strace recording of the stock daemon's tty writes into golden frames.

    strace -f -y -e trace=write,writev,pwrite64,pwritev,ioctl -xx -s 70000 -o stock.strace <daemon> ...
    tools/stock_capture.py stock.strace --out tests/golden/stock-v1.3/ [--tty ttyUSB]

Only calls on fds whose ``-y`` path matches --tty are used. DY frames are reassembled from
the byte stream, CRC-16 checked; GIF sessions (begin/chunk/end) are checked against the size
and CRC-32 in their begin frame; each GIF is decoded with our own decoder into PNG frames.
The report lists encoding facts (frames, delays, palette, partial frames, bytes), every
brightness/power command, and any tty bytes that could not be attributed to a frame.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chaotic_pixel.gfx.canvas import Canvas  # noqa: E402
from chaotic_pixel.gfx.gif import decode_gif  # noqa: E402
from chaotic_pixel.gfx.png import encode_png  # noqa: E402
from chaotic_pixel.protocol.dy_frame import HEADER, crc16_kermit, crc32_ieee  # noqa: E402

CALL_RE = re.compile(r"^(?:\[pid\s+)?(\d+)?\]?\s*(?:\d+\s+)?(write|writev|pwrite64|pwritev)\((\d+)<([^>]*)>,\s*(.*)$")
STR_RE = re.compile(r'"((?:\\x[0-9a-f]{2})*)"')


def _hex(s: str) -> bytes:
    return bytes(int(h, 16) for h in re.findall(r"\\x([0-9a-f]{2})", s))


def tty_bytes(lines, tty: str) -> tuple[bytes, list[str]]:
    """Concatenate the written buffers of every write-family call on a matching fd (in order)."""
    out = bytearray()
    calls = []
    for line in lines:
        line = line.rstrip("\n")
        m = CALL_RE.search(line)
        if not m:
            continue
        fd_path = m.group(4)
        if "\\x" in fd_path:   # with -xx strace hex-escapes the -y path too
            fd_path = _hex(fd_path).decode(errors="replace")
        if tty not in fd_path:
            continue
        name, rest = m.group(2), m.group(5)
        if name in ("write", "pwrite64"):
            sm = STR_RE.search(rest)
            if sm:
                out += _hex(sm.group(1))
        else:   # writev / pwritev: [{iov_base="..", iov_len=n}, ...]
            for sm in re.finditer(r'iov_base="((?:\\x[0-9a-f]{2})*)"', rest):
                out += _hex(sm.group(1))
        calls.append(name)
    return bytes(out), calls


def split_frames(stream: bytes) -> tuple[list[bytes], list[tuple[int, int]]]:
    frames, unattributed = [], []
    i = 0
    n = len(stream)
    while i < n:
        j = stream.find(HEADER, i)
        if j < 0:
            unattributed.append((i, n - i))
            break
        if j > i:
            unattributed.append((i, j - i))
        if j + 8 > n:
            unattributed.append((j, n - j))
            break
        total = 8 + int.from_bytes(stream[j + 4:j + 6], "big")
        raw = stream[j:j + total]
        if len(raw) == total and crc16_kermit(raw[:-2]) == int.from_bytes(raw[-2:], "big"):
            frames.append(raw)
            i = j + total
        else:
            unattributed.append((j, 2))
            i = j + 2
    return frames, unattributed


def sessions(frames: list[bytes]) -> tuple[list[dict], list[dict]]:
    out, commands = [], []
    cur = None
    for raw in frames:
        t, c, payload = raw[2], raw[3], raw[6:-2]
        if (t, c) == (1, 4):
            cur = {"size": int.from_bytes(payload[0:4], "big"), "crc": int.from_bytes(payload[4:8], "big"),
                   "data": bytearray(), "chunks": 0}
        elif (t, c) == (2, 2) and cur is not None:
            cur["data"] += payload[2:]
            cur["chunks"] += 1
        elif (t, c) == (1, 0x0B) and cur is not None:
            data = bytes(cur["data"])
            cur.update(bytes=len(data), size_ok=len(data) == cur["size"], crc_ok=crc32_ieee(data) == cur["crc"],
                       gif=data)
            out.append(cur)
            cur = None
        else:
            commands.append({"transport": t, "command": c, "payload": payload.hex(),
                             "name": {(1, 1): "power", (1, 2): "brightness", (1, 0x21): "builtin_animation",
                                      (1, 0xF0): "FACTORY_TEST"}.get((t, c), "unknown")})
    if cur is not None:
        cur.update(bytes=len(cur["data"]), size_ok=False, crc_ok=False, gif=bytes(cur["data"]), incomplete=True)
        out.append(cur)
    return out, commands


def analyse(strace_path: Path, out_dir: Path | None, tty: str = "ttyUSB") -> dict:
    lines = strace_path.read_text(errors="replace").splitlines()
    stream, calls = tty_bytes(lines, tty)
    frames, unattributed = split_frames(stream)
    sess, commands = sessions(frames)
    report = {"tty_bytes": len(stream), "write_calls": len(calls), "call_kinds": sorted(set(calls)),
              "frames": len(frames), "unattributed": [{"offset": o, "bytes": n} for o, n in unattributed],
              "commands": commands, "uploads": []}
    for i, s in enumerate(sess):
        entry = {"index": i, "size_in_begin": s["size"], "reassembled_bytes": s["bytes"], "size_ok": s["size_ok"],
                 "crc32_ok": s["crc_ok"], "chunks": s["chunks"]}
        if s["size_ok"] and s["crc_ok"]:
            try:
                g = decode_gif(s["gif"])
                entry.update(frames=len(g.frames), delays_ms=[f.delay_ms for f in g.frames],
                             palette=g.palette_size, partial_frames=g.partial_frames, loop=g.loop)
                if out_dir:
                    d = out_dir / f"upload-{i:03d}"
                    d.mkdir(parents=True, exist_ok=True)
                    (d / "upload.gif").write_bytes(s["gif"])
                    for k, f in enumerate(g.frames):
                        (d / f"frame-{k:02d}.png").write_bytes(encode_png(f.canvas))
                    cols = min(10, len(g.frames))
                    rows = (len(g.frames) + cols - 1) // cols
                    sheet = Canvas(cols * 66, rows * 56, fill=(30, 30, 30))
                    for k, f in enumerate(g.frames):
                        sheet.blit(f.canvas, (k % cols) * 66 + 1, (k // cols) * 56 + 1)
                    (d / "contact-sheet.png").write_bytes(encode_png(sheet, 4))
            except Exception as exc:   # report, never crash on odd stock output
                entry["decode_error"] = str(exc)
        else:
            entry["problem"] = "byte count or CRC-32 does not match the begin frame"
        report["uploads"].append(entry)
    report["ok"] = not report["unattributed"] and all(u["size_ok"] and u["crc32_ok"] for u in report["uploads"])
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "capture-report.json").write_text(json.dumps(report, indent=2) + "\n")
        readme = out_dir / "README"
        if not readme.exists():
            readme.write_text("stock V1.3 capture (private, not redistributable)\n")
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("strace")
    ap.add_argument("--out")
    ap.add_argument("--tty", default="ttyUSB")
    a = ap.parse_args(argv)
    rep = analyse(Path(a.strace), Path(a.out) if a.out else None, a.tty)
    print(json.dumps({k: v for k, v in rep.items() if k != "commands"} | {"commands": len(rep["commands"])}, indent=2))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
