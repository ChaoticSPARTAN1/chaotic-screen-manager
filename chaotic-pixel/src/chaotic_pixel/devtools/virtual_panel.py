# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""A virtual JSAUX PIXEL: a pty that speaks the DY protocol.

* checks CRC-16 of every frame and CRC-32/size of every GIF session,
* begin/chunk/end state machine, answers begin status 02 for content it already has,
* records power / brightness and every completed GIF (decoded with our decoder),
* fault injection: drop the next N replies, corrupt the next reply's CRC, reject
  the next begin/chunk/end, "unplug" (close the master).

Used by the tests and by the dev daemon (``--port-device <slave path>``).
"""

from __future__ import annotations

import os
import pty
import select
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..gfx.gif import DecodedGif, decode_gif
from ..gfx.png import encode_png
from ..protocol.dy_frame import HEADER, build_standard_frame, crc16_kermit, crc32_ieee


@dataclass
class Faults:
    drop_replies: int = 0
    corrupt_replies: int = 0
    reject_begin: int = 0
    reject_chunk: int = 0
    reject_end: int = 0


@dataclass
class PanelState:
    power: bool | None = None
    brightness: int | None = None
    gifs: list[bytes] = field(default_factory=list)
    decoded: list[DecodedGif] = field(default_factory=list)
    frames_in: int = 0
    bad_crc: int = 0
    session_errors: list[str] = field(default_factory=list)
    commands: list[tuple[int, int, bytes]] = field(default_factory=list)
    begins_skipped: int = 0


class VirtualPanel:
    def __init__(self, out_dir: str | Path | None = None, decode: bool = True) -> None:
        self.master, slave = pty.openpty()
        self.slave_path = os.ttyname(slave)
        self._slave_keepalive = slave   # keep the pty alive between daemon opens
        self.out_dir = Path(out_dir) if out_dir else None
        self.decode = decode
        self.state = PanelState()
        self.faults = Faults()
        self._buf = bytearray()
        self._session: dict | None = None
        self._stored_crc: tuple[int, int] | None = None
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._stop = False
        self._thread = threading.Thread(target=self._loop, name="virtual-panel", daemon=True)
        self._thread.start()

    # ---- control --------------------------------------------------------------------
    def close(self) -> None:
        self._stop = True
        self._thread.join(2)
        for fd in (self.master, self._slave_keepalive):
            try:
                os.close(fd)
            except OSError:
                pass

    def wait_for(self, predicate, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._changed:
            while not predicate(self.state):
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._changed.wait(left)
            return True

    @property
    def last_image(self):
        return self.state.decoded[-1].frames[0].canvas if self.state.decoded else None

    # ---- protocol ---------------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop:
            try:
                r, _, _ = select.select([self.master], [], [], 0.05)
            except (OSError, ValueError):
                return
            if not r:
                continue
            try:
                data = os.read(self.master, 4096)
            except OSError:
                time.sleep(0.02)
                continue
            if not data:
                continue
            self._buf += data
            while True:
                frame = self._extract()
                if frame is None:
                    break
                self._handle(frame)

    def _extract(self) -> bytes | None:
        buf = self._buf
        start = buf.find(HEADER)
        if start < 0:
            buf.clear()
            return None
        del buf[:start]
        if len(buf) < 8:
            return None
        total = 8 + int.from_bytes(buf[4:6], "big")
        if len(buf) < total:
            return None
        raw = bytes(buf[:total])
        del buf[:total]
        return raw

    def _reply(self, ttype: int, cmd: int, status: int) -> None:
        f = self.faults
        if f.drop_replies > 0:
            f.drop_replies -= 1
            return
        frame = bytearray(build_standard_frame(ttype, cmd, bytes([status])))
        if f.corrupt_replies > 0:
            f.corrupt_replies -= 1
            frame[-1] ^= 0xFF
        try:
            os.write(self.master, bytes(frame))
        except OSError:
            pass

    def _handle(self, raw: bytes) -> None:
        with self._changed:
            st = self.state
            st.frames_in += 1
            if crc16_kermit(raw[:-2]) != int.from_bytes(raw[-2:], "big"):
                st.bad_crc += 1
                self._changed.notify_all()
                return
            ttype, cmd = raw[2], raw[3]
            payload = raw[6:-2]
            st.commands.append((ttype, cmd, payload))
            status = 0x01
            f = self.faults
            if (ttype, cmd) == (0x01, 0x01):
                st.power = payload[:1] == b"\x01"
            elif (ttype, cmd) == (0x01, 0x02):
                st.brightness = payload[0] if payload else None
            elif (ttype, cmd) == (0x01, 0x04):
                size = int.from_bytes(payload[0:4], "big")
                crc = int.from_bytes(payload[4:8], "big")
                if f.reject_begin > 0:
                    f.reject_begin -= 1
                    status = 0x00
                elif self._stored_crc == (size, crc):
                    status = 0x02
                    st.begins_skipped += 1
                    self._session = {"size": size, "crc": crc, "data": None, "seq": 0}
                else:
                    self._session = {"size": size, "crc": crc, "data": bytearray(), "seq": 0}
            elif (ttype, cmd) == (0x02, 0x02):
                seq = int.from_bytes(payload[0:2], "big")
                if f.reject_chunk > 0:
                    f.reject_chunk -= 1
                    status = 0x00
                elif self._session is None or self._session["data"] is None:
                    status = 0x00
                    st.session_errors.append("chunk without session")
                else:
                    if seq == self._session["seq"]:
                        self._session["data"] += payload[2:]
                        self._session["seq"] += 1
                    elif seq != self._session["seq"] - 1:   # a retried chunk is fine
                        st.session_errors.append(f"sequence {seq} != {self._session['seq']}")
                        status = 0x00
            elif (ttype, cmd) == (0x01, 0x0B):
                s = self._session
                self._session = None
                if f.reject_end > 0:
                    f.reject_end -= 1
                    status = 0x00
                elif s is None:
                    status = 0x00
                elif s["data"] is not None:
                    data = bytes(s["data"])
                    if len(data) != s["size"] or crc32_ieee(data) != s["crc"]:
                        st.session_errors.append(f"size/crc mismatch {len(data)} vs {s['size']}")
                        status = 0x00
                    else:
                        self._stored_crc = (s["size"], s["crc"])
                        self._store(data)
            elif cmd == 0xF0:
                st.session_errors.append("FACTORY TEST COMMAND RECEIVED")
                status = 0x00
            self._changed.notify_all()
        if (ttype, cmd) == (0x01, 0x02):
            # Real V1.3 firmware never acknowledges BRIGHTNESS (live capture
            # 2026-11-14, stock daemon and Chaotic both): stay silent like it.
            return
        self._reply(ttype, cmd, status)

    def _store(self, data: bytes) -> None:
        st = self.state
        st.gifs.append(data)
        if self.decode:
            try:
                dec = decode_gif(data)
            except Exception as exc:  # pragma: no cover
                st.session_errors.append(f"undecodable GIF: {exc}")
                return
            st.decoded.append(dec)
            if self.out_dir:
                self.out_dir.mkdir(parents=True, exist_ok=True)
                n = len(st.gifs)
                (self.out_dir / f"upload-{n:04d}.gif").write_bytes(data)
                (self.out_dir / f"upload-{n:04d}.png").write_bytes(encode_png(dec.frames[0].canvas, 4))
                (self.out_dir / "latest.png").write_bytes(encode_png(dec.frames[0].canvas, 4))


def main(argv=None) -> int:  # pragma: no cover - interactive tool
    import argparse

    ap = argparse.ArgumentParser(description="virtual JSAUX PIXEL on a pty")
    ap.add_argument("--out", default="virtual-panel-out", help="directory for received GIFs/PNGs")
    args = ap.parse_args(argv)
    vp = VirtualPanel(args.out)
    print(vp.slave_path, flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        vp.close()
    return 0
