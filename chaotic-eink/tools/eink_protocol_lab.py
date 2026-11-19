#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""E-Ink protocol lab (LIVE, talks to the panel directly; stop the daemon first).

Answers two questions for E-Ink game display:
  A. How fast can a full frame go if we don't wait for a GATT write response per packet?
  B. Does the firmware accept a *partial* frame (only the packets that changed), and does
     it still do the black-flash full refresh?

Every frame carries a big label (A1, A2, ... B2) so the person watching the panel can
report what happened.  After each send the panel is queried (CMD_QUERY_INFO) to prove it
is still responsive; the burst steps abort if it is not.

Usage:  systemctl --user stop chaotic-eink-daemon
        python3 tools/eink_protocol_lab.py [--address AA:BB:CC:DD:EE:FF] [--pause 8]
        systemctl --user start chaotic-eink-daemon
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import json
import os
import sys
import time

for site in sorted(glob.glob(os.path.expanduser("~/.local/share/chaotic-eink/runtime/site-*")))[-1:]:
    sys.path.insert(0, site)
from bleak import BleakClient, BleakScanner                      # noqa: E402
from PIL import Image, ImageDraw, ImageFont                       # noqa: E402

WRITE_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
NOTIFY_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"
HEADER_CMD, FOOTER_CMD, CMD_QUERY_INFO, CMD_SEND_DATA = 0xAC, 0xCA, 0x00, 0x02
W, H = 648, 480
FONT = os.path.expanduser("~/.local/share/chaotic-eink/app/fonts/DejaVuSans-Bold.ttf")


def frame_bytes(label: str, sub: str, pattern: bool = False, band: tuple | None = None) -> bytes:
    im = Image.new("1", (W, H), 1)
    d = ImageDraw.Draw(im)
    if pattern:                                   # recognisable background for the partial test
        for x in range(0, W, 24):
            d.line((x, 0, x, H), fill=0, width=1)
        for y in range(0, H, 24):
            d.line((0, y, W, y), fill=0, width=1)
    big, small = ImageFont.truetype(FONT, 120), ImageFont.truetype(FONT, 30)
    if band is None:
        d.rectangle((60, 120, 588, 360), fill=1)
        d.text((W // 2, 210), label, fill=0, font=big, anchor="mm")
        d.text((W // 2, 320), sub, fill=0, font=small, anchor="mm")
    else:                                         # only rows band[0]..band[1] differ
        y0, y1 = band
        d.rectangle((0, y0, W - 1, y1), fill=0)
        d.text((W // 2, (y0 + y1) // 2), f"{label}  {sub}", fill=1, font=small, anchor="mm")
    return im.tobytes()                           # mode-1 raw = panel format (bit set = white)


def packets(data: bytes, size: int, only: set | None = None):
    total = (len(data) + size - 1) // size
    for i in range(total):
        if only is not None and i not in only:
            continue
        chunk = data[i * size:(i + 1) * size].ljust(size, b"\x00")
        yield i, bytes([HEADER_CMD, CMD_SEND_DATA, i >> 8, i & 0xFF]) + chunk + bytes([FOOTER_CMD])


class Lab:
    def __init__(self, client):
        self.c = client
        self.notes = []
        self.packet_size = 108

    def _on_notify(self, _s, data):
        self.notes.append((time.monotonic(), bytes(data)))

    async def query(self, timeout=3.0) -> dict | None:
        self.notes.clear()
        await self.c.write_gatt_char(WRITE_UUID, bytes([HEADER_CMD, CMD_QUERY_INFO, 0x00, FOOTER_CMD]), response=True)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for _, raw in self.notes:   # 0x91 <cmd> <9-byte payload> 0x19 (upstream parse_response_frame)
                if len(raw) == 12 and raw[0] == 0x91 and raw[1] == CMD_QUERY_INFO and raw[-1] == 0x19:
                    p = raw[2:11]
                    self.packet_size = (p[6] << 8) | p[7]
                    return {"w": (p[2] << 8) | p[3], "h": (p[4] << 8) | p[5], "packet": self.packet_size,
                            "battery": p[8]}
            await asyncio.sleep(0.05)
        return None

    async def send(self, data: bytes, *, ack: bool, gap_ms: float = 0.0, only: set | None = None) -> float:
        t0 = time.monotonic()
        n = 0
        for _, pkt in packets(data, self.packet_size, only):
            await self.c.write_gatt_char(WRITE_UUID, pkt, response=ack)
            n += 1
            if gap_ms:
                await asyncio.sleep(gap_ms / 1000.0)
        return round(time.monotonic() - t0, 2)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--address", default=None,
                    help="panel BLE address (default: device_address from the Chaotic E-Ink settings)")
    ap.add_argument("--pause", type=float, default=8.0)
    ap.add_argument("--steps", default="A,B", help="which groups to run: A (speed), B (partial)")
    args = ap.parse_args()
    if not args.address:      # the paired panel from the Chaotic E-Ink settings
        try:
            cfg = json.loads(open(os.path.expanduser("~/.config/chaotic-eink/settings.json")).read())
            args.address = cfg.get("device_address")
        except (OSError, ValueError):
            pass
    if not args.address:
        ap.error("no --address and no device_address in ~/.config/chaotic-eink/settings.json")

    report, props = [], []
    size_box = {"size": 108}

    async def step(name, sub, data, **kw):
        """One step = one BLE session: the firmware draws a frame only when the link closes."""
        nonlocal props
        print(f"\n[{name}] {sub} ...", flush=True)
        t0 = time.monotonic()
        dev = await BleakScanner.find_device_by_address(args.address, timeout=20.0)
        if dev is None:
            print("   panel not found")
            report.append({"step": name, "what": sub, "error": "not found"})
            return False
        async with BleakClient(dev, timeout=20.0) as client:
            t_conn = time.monotonic()
            if not props:
                props = next((ch.properties for s in client.services for ch in s.characteristics
                              if ch.uuid.lower() == WRITE_UUID.lower()), [])
                print("   write characteristic properties:", props)
            lab = Lab(client)
            await client.start_notify(NOTIFY_UUID, lab._on_notify)
            info = await lab.query()
            size_box["size"] = lab.packet_size
            secs = await lab.send(data(lab.packet_size) if callable(data) else data, **kw)
            # Exactly upstream's order: data, stop_notify, disconnect.  NO query after the data:
            # the firmware draws on disconnect, and traffic in between left the A1 draw dark.
            if not kw.get("ack", True):
                await asyncio.sleep(0.3)      # let BlueZ drain queued no-ack writes first
            alive = info
            await client.stop_notify(NOTIFY_UUID)
            t_disc0 = time.monotonic()
        t_end = time.monotonic()
        r = {"step": name, "what": sub, "connect_s": round(t_conn - t0, 2), "send_s": secs,
             "disconnect_s": round(t_end - t_disc0, 2), "total_s": round(t_end - t0, 2),
             "panel_responds": bool(info and alive)}
        report.append(r)
        print("   ", json.dumps(r), flush=True)
        await asyncio.sleep(args.pause)
        return bool(alive)

    # A: speed of a full frame
    if "A" in args.steps.upper():
      await step("A1", "acked (today)", frame_bytes("A1", "acked, like today"), ack=True)
    for name, gap in (("A2", 8.0), ("A3", 3.0), ("A4", 0.0)) if "A" in args.steps.upper() else ():
        if "write-without-response" not in props:
            print("no write-without-response; A2-A4 skipped"); break
        if not await step(name, f"no-ack, {gap:g} ms gap",
                          frame_bytes(name, f"no ack, {gap:g} ms between packets"), ack=False, gap_ms=gap):
            print("panel stopped answering; skipping faster steps"); break

    # B: partial frames on top of a full patterned frame
    band = (200, 280)
    bpr = W // 8
    if "B" in args.steps.upper():
      await step("B0", "full patterned frame", frame_bytes("B0", "full frame: grid background", pattern=True), ack=True)
    size = size_box["size"]
    changed = {i for i in range((band[0] * bpr) // size, (band[1] * bpr + bpr) // size + 1)}
    if "B" in args.steps.upper():
      await step("B1", f"only {len(changed)} changed packets",
               frame_bytes("B1", "PARTIAL", pattern=True, band=band), ack=True, only=changed)
    last = (W * H // 8 + size - 1) // size - 1
    if "B" in args.steps.upper():
      await step("B2", f"{len(changed)} changed packets + last packet",
               frame_bytes("B2", "PARTIAL + last packet", pattern=True, band=band), ack=True, only=changed | {last})

    out = os.path.expanduser("~/.local/state/chaotic-eink/protocol-lab-last.json")
    with open(out, "w") as fh:
        json.dump({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "properties": props, "results": report}, fh, indent=2)
    print(f"\nreport: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
