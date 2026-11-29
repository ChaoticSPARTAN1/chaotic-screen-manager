# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Forked from JSAUX-Open-Source/JSAUX-PIXEL protocols/usb/transport.py at fb46dc8 (MIT, see NOTICE).
# Portions Copyright (c) 2026 JSAUX, under the MIT licence in ../../../upstream/JSAUX-LICENSE.txt.
# Changes (see ../../../upstream/patches/transport.diff): the pyserial backend is replaced by
# serial_posix.PosixSerial and port listing by discovery.list_allowlisted (sysfs, never opens a device).
# GIF sessions validate replies and support a full repaint when the panel caches an image.
"""Host USB-serial transport for DY frames (open / write / reply / GIF session)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Iterable

from .dy_frame import (
    DEFAULT_BAUDRATE,
    HEADER,
    EncodedTransfer,
    ParsedFrame,
    build_brightness,
    build_builtin_animation,
    build_screen_power,
    encode_gif_upload,
    is_known_usb_ids,
    parse_frame,
)

WRITE_TIMEOUT_S = 1.0
REPLY_TIMEOUT_S = 1.0
INTER_PACKET_DELAY_S = 0.012
PACKET_RETRIES = 3
SESSION_RETRIES = 2
READ_CHUNK = 256


class TransportError(RuntimeError):
    """Raised when the serial link or device rejects a transfer."""


@dataclass(frozen=True)
class PortInfo:
    device: str
    vid: int | None
    pid: int | None
    description: str = ""


def list_candidate_ports(list_ports_fn=None) -> list[PortInfo]:
    """Return serial ports whose USB VID/PID match the published allowlist."""
    if list_ports_fn is None:
        from .discovery import list_allowlisted

        return [PortInfo(device=p.device, vid=p.vid, pid=p.pid, description=p.description)
                for p in list_allowlisted()]
    found: list[PortInfo] = []
    for port in list_ports_fn():
        vid = getattr(port, "vid", None)
        pid = getattr(port, "pid", None)
        if vid is None or pid is None:
            continue
        if not is_known_usb_ids(int(vid), int(pid)):
            continue
        found.append(
            PortInfo(
                device=str(port.device),
                vid=int(vid),
                pid=int(pid),
                description=str(getattr(port, "description", "") or ""),
            )
        )
    return found


def _read_frame(
    serial_obj,
    *,
    timeout_s: float,
    expect_transport: int | None,
    expect_command: int | None,
) -> ParsedFrame:
    deadline = time.monotonic() + timeout_s
    buf = bytearray()
    while time.monotonic() < deadline:
        waiting = max(0.0, deadline - time.monotonic())
        serial_obj.timeout = min(0.05, waiting) if waiting else 0
        chunk = serial_obj.read(READ_CHUNK)
        if chunk:
            buf.extend(chunk)
            frame = _try_extract_frame(buf, expect_transport, expect_command)
            if frame is not None:
                return frame
        else:
            time.sleep(0.005)
    raise TransportError("reply timeout")


def _try_extract_frame(
    buf: bytearray,
    expect_transport: int | None,
    expect_command: int | None,
) -> ParsedFrame | None:
    while True:
        start = buf.find(HEADER)
        if start < 0:
            # Serial reads may split the two-byte header.
            if buf.endswith(HEADER[:1]):
                del buf[:-1]
            else:
                buf.clear()
            return None
        if start > 0:
            del buf[:start]
        if len(buf) < 8:
            return None
        payload_length = int.from_bytes(buf[4:6], "big")
        total = 8 + payload_length
        if len(buf) < total:
            return None
        raw = bytes(buf[:total])
        del buf[:total]
        try:
            parsed = parse_frame(raw)
        except ValueError:
            continue
        if expect_transport is not None and parsed.transport_type != expect_transport:
            continue
        if expect_command is not None and parsed.command != expect_command:
            continue
        return parsed


class UsbSerialTransport:
    """Open a serial port and exchange DY frames with timeout / retry policy."""

    def __init__(
        self,
        port: str | None = None,
        *,
        baudrate: int = DEFAULT_BAUDRATE,
        write_timeout_s: float = WRITE_TIMEOUT_S,
        reply_timeout_s: float = REPLY_TIMEOUT_S,
        inter_packet_delay_s: float = INTER_PACKET_DELAY_S,
        packet_retries: int = PACKET_RETRIES,
        session_retries: int = SESSION_RETRIES,
        serial_factory: Callable[..., object] | None = None,
        auto_open: bool = True,
    ) -> None:
        self.baudrate = int(baudrate)
        self.write_timeout_s = float(write_timeout_s)
        self.reply_timeout_s = float(reply_timeout_s)
        self.inter_packet_delay_s = float(inter_packet_delay_s)
        self.packet_retries = max(1, int(packet_retries))
        self.session_retries = max(1, int(session_retries))
        self._serial_factory = serial_factory
        self._serial = None
        self.port = port
        if auto_open:
            self.open(port)

    def open(self, port: str | None = None) -> None:
        if self._serial is not None:
            return
        device = port or self.port
        if not device:
            candidates = list_candidate_ports()
            if not candidates:
                raise TransportError("no allowlisted USB serial device found")
            device = candidates[0].device
        self.port = device
        if self._serial_factory is not None:
            self._serial = self._serial_factory(
                port=device,
                baudrate=self.baudrate,
                timeout=self.reply_timeout_s,
                write_timeout=self.write_timeout_s,
            )
        else:
            from .serial_posix import PosixSerial

            self._serial = PosixSerial(
                port=device,
                baudrate=self.baudrate,
                timeout=self.reply_timeout_s,
                write_timeout=self.write_timeout_s,
            )

    def close(self) -> None:
        serial_obj = self._serial
        self._serial = None
        if serial_obj is not None:
            close = getattr(serial_obj, "close", None)
            if callable(close):
                close()

    def __enter__(self) -> "UsbSerialTransport":
        self.open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def exchange(
        self,
        frame: bytes,
        *,
        expect_transport: int | None = None,
        expect_command: int | None = None,
        reply_timeout_s: float | None = None,
    ) -> ParsedFrame:
        if self._serial is None:
            raise TransportError("serial port is not open")
        if expect_transport is None and len(frame) >= 3:
            expect_transport = frame[2]
        if expect_command is None and len(frame) >= 4:
            expect_command = frame[3]
        timeout = self.reply_timeout_s if reply_timeout_s is None else float(reply_timeout_s)
        last_error: Exception | None = None
        for attempt in range(self.packet_retries):
            try:
                if attempt:
                    time.sleep(self.inter_packet_delay_s)
                self._write(frame)
                time.sleep(self.inter_packet_delay_s)
                return _read_frame(
                    self._serial,
                    timeout_s=timeout,
                    expect_transport=expect_transport,
                    expect_command=expect_command,
                )
            except (TransportError, OSError, ValueError) as exc:
                last_error = exc
        raise TransportError(f"exchange failed after retries: {last_error}")

    def send(self, frame: bytes) -> None:
        """Write a frame the firmware does not acknowledge (brightness), then pace.

        Live capture 2026-11-14 (stock V1.3 daemon under strace, and Chaotic on the
        same panel): the panel never replies to BRIGHTNESS (DY 01 02 ...), while
        POWER, GIF begin/chunk/end do reply. Stock writes brightness without waiting;
        waiting for a reply made every reconnect fail after 3 x reply timeout.
        """
        if self._serial is None:
            raise TransportError("serial port is not open")
        self._write(frame)
        time.sleep(self.inter_packet_delay_s)

    def set_power(self, enabled: bool) -> ParsedFrame:
        return self.exchange(build_screen_power(enabled))

    def set_brightness(self, brightness: int) -> None:
        self.send(build_brightness(brightness))

    def play_animation(self, animation_id: int) -> ParsedFrame:
        return self.exchange(build_builtin_animation(animation_id))

    def upload_gif(self, gif_data: bytes, *, chunk_size: int | None = None,
                   cache_alternative: bytes | None = None) -> ParsedFrame:
        if not gif_data:
            raise TransportError("gif payload is empty")
        kwargs = {} if chunk_size is None else {"chunk_size": int(chunk_size)}
        transfer = encode_gif_upload(gif_data, **kwargs)
        last_error: Exception | None = None
        for _ in range(self.session_retries):
            try:
                finish, cached = self._upload_gif_once(transfer)
                if cached and cache_alternative is not None:
                    finish, cached = self._upload_gif_once(encode_gif_upload(cache_alternative, **kwargs))
                    if cached:
                        raise TransportError("device skipped both GIF transfers during repaint")
                return finish
            except TransportError as exc:
                last_error = exc
                time.sleep(self.inter_packet_delay_s)
        raise TransportError(f"gif upload failed after session retries: {last_error}")

    def _upload_gif_once(self, transfer: EncodedTransfer) -> tuple[ParsedFrame, bool]:
        begin = self.exchange(transfer.preamble)
        if not begin.payload or begin.payload[0] == 0x00:
            raise TransportError("device rejected GIF begin")
        cached = begin.payload[0] == 0x02
        if not cached:
            for chunk in transfer.chunks:
                reply = self.exchange(chunk)
                if not reply.payload or reply.payload[0] == 0x00:
                    raise TransportError("device rejected GIF chunk")
        finish_timeout = min(30.0, max(self.reply_timeout_s, 1.0 + len(transfer.chunks) * 0.05))
        finish = self.exchange(transfer.finish, reply_timeout_s=finish_timeout)
        if not finish.payload or finish.payload[0] == 0x00:
            raise TransportError("device rejected GIF finalize")
        return finish, cached

    def _drain_input(self) -> None:
        """Drop stale RX bytes so a previous reply cannot match the next command."""
        serial_obj = self._serial
        if serial_obj is None:
            return
        reset = getattr(serial_obj, "reset_input_buffer", None)
        if callable(reset):
            try:
                reset()
                return
            except OSError:
                pass
        # Fallback for test doubles / odd backends without reset_input_buffer.
        waiting = getattr(serial_obj, "in_waiting", 0)
        try:
            pending = int(waiting() if callable(waiting) else waiting)
        except (TypeError, ValueError, OSError):
            pending = 0
        if pending > 0:
            try:
                serial_obj.read(pending)
            except OSError:
                return

    def _write(self, frame: bytes) -> None:
        self._drain_input()
        written = self._serial.write(frame)
        flush = getattr(self._serial, "flush", None)
        if callable(flush):
            flush()
        if written is not None and int(written) != len(frame):
            raise TransportError(f"short write: {written}/{len(frame)}")


def iter_ports_as_dicts(ports: Iterable[PortInfo]) -> list[dict]:
    return [
        {
            "device": p.device,
            "vid": None if p.vid is None else f"0x{p.vid:04X}",
            "pid": None if p.pid is None else f"0x{p.pid:04X}",
            "description": p.description,
        }
        for p in ports
    ]
