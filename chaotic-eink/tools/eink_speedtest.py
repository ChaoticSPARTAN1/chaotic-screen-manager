#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""E-Ink update speed + flash test (LIVE: drives the real panel through the daemon).

Pushes a sequence of labelled test frames through the normal Chaotic send path and
reports, per frame, where the time goes (BLE connect vs packet transfer) from the
daemon journal.  Each frame shows a big step number so whoever watches the panel can
note which steps flashed black (full refresh) and which did not.

Steps (designed to find what makes the firmware choose a full refresh):
  1 baseline      new image vs whatever was on the panel
  2 small change  same image, only a small counter differs (~1 % of pixels)
  3 identical     exact same bytes as step 2
  4 inverted      almost every pixel changes (black background)
  5 back-to-back  white frame sent immediately after 4 (no pause)

Usage:  python3 tools/eink_speedtest.py [--pause 6] [--out report.json]
Needs: Chaotic owning the panel (chaotic-eink handoff chaotic), Pillow (uses the
installed runtime site automatically).  Afterwards it re-sends the normal screen.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CLI = os.path.expanduser("~/.local/bin/chaotic-eink")
UNIT = "chaotic-eink-daemon"
W, H = 648, 480


def _pillow():
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: F401
    except ImportError:
        sites = sorted(glob.glob(os.path.expanduser("~/.local/share/chaotic-eink/runtime/site-*")))
        if not sites:
            sys.exit("Pillow not found (no chaotic-eink runtime site)")
        sys.path.insert(0, sites[-1])
    from PIL import Image, ImageDraw, ImageFont
    return Image, ImageDraw, ImageFont


def make_frames(tmp: Path) -> list[tuple[str, Path]]:
    Image, ImageDraw, ImageFont = _pillow()
    fdir = Path(os.path.expanduser("~/.local/share/chaotic-eink/app/fonts"))
    big = ImageFont.truetype(str(fdir / "DejaVuSans-Bold.ttf"), 150)
    mid = ImageFont.truetype(str(fdir / "DejaVuSans-Bold.ttf"), 34)
    small = ImageFont.truetype(str(fdir / "DejaVuSans.ttf"), 26)

    def frame(step: int, title: str, counter: str, invert: bool = False) -> Image.Image:
        fg, bg = (0, 255) if not invert else (255, 0)
        im = Image.new("L", (W, H), bg)
        d = ImageDraw.Draw(im)
        d.text((W // 2, 150), str(step), fill=fg, font=big, anchor="mm")
        d.text((W // 2, 290), title.upper(), fill=fg, font=mid, anchor="mm")
        d.text((W // 2, 360), f"speed test  ·  {counter}", fill=fg, font=small, anchor="mm")
        return im

    specs = [
        ("baseline", frame(1, "baseline", "frame A")),
        ("small change", frame(2, "baseline", "frame B")),     # same layout as 1, counter text differs
        ("identical", None),                                    # = step 2 bytes
        ("inverted", frame(4, "inverted", "frame C", invert=True)),
        ("back-to-back", frame(5, "back to back", "frame D")),
    ]
    out, prev = [], None
    for i, (name, im) in enumerate(specs, 1):
        path = tmp / f"step{i}.png"
        if im is None:
            path = prev
        else:
            im.save(path)
        out.append((name, path))
        prev = path
    return out


def journal_since(since: float) -> list[tuple[float, str]]:
    raw = subprocess.run(["journalctl", "--user", "-u", UNIT, "--since", f"@{since:.3f}", "-o", "short-unix",
                          "--no-pager"], capture_output=True, text=True).stdout
    rows = []
    for line in raw.splitlines():
        m = re.match(r"^(\d+\.\d+)\s+\S+\s+[^:]+:\s+(.*)$", line)
        if m:
            rows.append((float(m.group(1)), m.group(2)))
    return rows


def analyse(rows: list[tuple[float, str]]) -> dict:
    t = {}
    for ts, msg in rows:
        if "Preparing" in msg and "bytes" in msg and "prepare" not in t:
            t["prepare"] = ts
        elif "Device info:" in msg and "connected" not in t:
            t["connected"] = ts
            m = re.search(r"payload=(\d+), (\d+) packets", msg)
            if m:
                t["packet_size"], t["packets"] = int(m.group(1)), int(m.group(2))
        elif "Image sent" in msg and "sent" not in t:
            t["sent"] = ts
        elif "Send complete" in msg and "complete" not in t:
            t["complete"] = ts
            t["ok"] = "ok=True" in msg
        elif "ACK" in msg:
            t["ack_mode"] = "gatt-write-response" if "GATT Write" in msg else msg[-60:]
    r = {k: t.get(k) for k in ("packets", "packet_size", "ok", "ack_mode")}
    if "prepare" in t and "connected" in t:
        r["connect_s"] = round(t["connected"] - t["prepare"], 2)
    if "connected" in t and "sent" in t:
        r["transfer_s"] = round(t["sent"] - t["connected"], 2)
        if t.get("packets"):
            r["ms_per_packet"] = round(1000 * (t["sent"] - t["connected"]) / t["packets"], 1)
    if "prepare" in t and "complete" in t:
        r["total_s"] = round(t["complete"] - t["prepare"], 2)
    return r


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pause", type=float, default=6.0, help="seconds to wait after each frame (watch for the flash)")
    ap.add_argument("--out", default=os.path.expanduser("~/.local/state/chaotic-eink/speedtest-last.json"))
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="eink-speedtest-"))
    results = []
    # Remember the ACTIVE target (not just the last frame: right after a restart that is the
    # splash) so we can put it back afterwards.
    try:
        info = json.loads(subprocess.run([CLI, "info"], capture_output=True, text=True).stdout or "{}")
        target = (info.get("refresh") or {}).get("target") or []
    except ValueError:
        target = []
    try:
        before = json.loads(subprocess.run([CLI, "last-frame"], capture_output=True, text=True).stdout or "{}")
    except ValueError:
        before = {}
    if len(target) == 2 and target[0] == "chaotic" and target[1] not in ("splash", None):
        before_mode = f"screen:{target[1]}"
    else:
        before_mode = before.get("mode") or "clock"
    if before_mode in ("screen:splash", "custom", "text") or before_mode.startswith("screen:splash"):
        before_mode = "clock"
    try:
        steps = make_frames(tmp)
        for i, (name, path) in enumerate(steps, 1):
            print(f"step {i}/{len(steps)}: {name} ...", flush=True)
            t0 = time.time()
            proc = subprocess.run([CLI, "push", "image", str(path), "--no-dither", "--fit", "stretch"],
                                  capture_output=True, text=True, timeout=180)
            t1 = time.time()
            time.sleep(1.0)  # let the journal flush
            r = {"step": i, "name": name, "cli_wall_s": round(t1 - t0, 2), "cli_rc": proc.returncode}
            r.update(analyse(journal_since(t0 - 0.5)))
            results.append(r)
            print("   " + json.dumps({k: v for k, v in r.items() if k not in ("step", "name")}), flush=True)
            if i != 4:            # step 5 is sent back-to-back after step 4
                time.sleep(args.pause)
    finally:
        for p in tmp.glob("*"):
            p.unlink()
        tmp.rmdir()
        # A pushed image becomes the active "custom" target, so 'refresh' alone would keep showing
        # the last test frame: explicitly re-show the screen that was up before the test.
        if before_mode.startswith("screen:"):
            subprocess.run([CLI, "screens", "show", before_mode.split(":", 1)[1]], capture_output=True)
        else:
            subprocess.run([CLI, "show", before_mode if before_mode != "custom" else "clock"], capture_output=True)

    report = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=2))
    print("\nstep  name           connect  transfer  ms/pkt  total   ok")
    for r in results:
        print(f"{r['step']:>4}  {r['name']:<13} {r.get('connect_s','?'):>7}  {r.get('transfer_s','?'):>8}"
              f"  {r.get('ms_per_packet','?'):>6}  {r.get('total_s','?'):>5}   {r.get('ok')}")
    print(f"\nreport: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
