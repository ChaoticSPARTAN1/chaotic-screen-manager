# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The radio boundary: a frame tap on every transport, plus a simulated panel.

Upstream talks to the panel only through three module globals of ``main``
(``BleakClient``, ``BleakScanner``, ``get_global_bluez_manager``) and ``bluetoothctl``
subprocesses inside a handful of ``EInkCore`` methods.  We swap those globals:

* ``real``    -- bleak's ``BleakClient`` subclassed only to *tap* display-data writes, so
                 ``last_frame.png`` is exactly what was sent (after upstream's battery
                 re-render).  Every call still goes to bleak unchanged.
* ``sim``     -- a simulated JSAUX E-INK panel that speaks the documented protocol
                 (device-info query, ``AC 02 idx… CA`` data packets, ``91 02 00 19`` ACKs).
                 Upstream's *real* send path (locks, retries, progress, ``_last_transfer``)
                 runs against it, which is what makes dry-run a faithful test.
* ``blocked`` -- standby: every connect raises; scans find nothing.

The tap is also the seam for a future fast frame stream (E-Ink games): a transport
that keeps one connection open and streams frames can slot in here without touching
upstream or the render path.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

SERVICE_UUID = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
WRITE_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
NOTIFY_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"
HEADER_CMD, FOOTER_CMD, HEADER_RSP, FOOTER_RSP = 0xAC, 0xCA, 0x91, 0x19
CMD_QUERY_INFO, CMD_SEND_DATA = 0x00, 0x02
WIDTH, HEIGHT = 648, 480
FRAME_BYTES = WIDTH * HEIGHT // 8
SIM_ADDRESS = "00:00:00:00:00:00"
SIM_NAME = "JSAUX E-INK"

# What the documented protocol offers.  No partial-window command is known for this
# panel (only full-frame CMD_SEND_DATA), so fast mode streams full frames.
CAPABILITIES = {"partial_refresh": False, "persistent_connection": True, "frame_bytes": FRAME_BYTES}
KEEP_CONNECTED_IDLE_SEC = 75.0   # > the 60 s clock cadence, so a steady panel stays connected

FrameSink = Callable[[bytes, dict], None]


class FrameAssembler:
    """Rebuilds whole frames from display-data packets written to WRITE_UUID."""

    def __init__(self, sink: FrameSink, frame_bytes: int = FRAME_BYTES):
        self.sink = sink
        self.frame_bytes = frame_bytes
        self._buffer = bytearray(frame_bytes)
        self._received = 0
        self._packet_size = 0

    def reset(self) -> None:
        self._received = 0

    def feed(self, packet: bytes, meta: dict | None = None) -> bool:
        """Returns True when ``packet`` completed a frame (and the sink was called)."""
        data = bytes(packet)
        if len(data) < 6 or data[0] != HEADER_CMD or data[1] != CMD_SEND_DATA or data[-1] != FOOTER_CMD:
            return False
        index = (data[2] << 8) | data[3]
        payload = data[4:-1]
        if index == 0:
            self._received = 0
            self._packet_size = len(payload)
        if not self._packet_size:
            return False
        start = index * self._packet_size
        if start >= self.frame_bytes:
            return False
        chunk = payload[: self.frame_bytes - start]
        self._buffer[start:start + len(chunk)] = chunk
        self._received = max(self._received, start + len(chunk))
        if self._received >= self.frame_bytes:
            self._received = 0
            self.sink(bytes(self._buffer), dict(meta or {}))
            return True
        return False


@dataclass
class SimulatedPanel:
    address: str = SIM_ADDRESS
    name: str = SIM_NAME
    battery: int = 87
    packet_size: int = 108
    transfer_sec: float = 3.0
    rssi: int = -48
    reachable: bool = True
    frames: int = 0
    connections: int = 0
    log: list = field(default_factory=list)

    def device_info_frame(self) -> bytes:
        payload = bytes([0x01, 0x00, WIDTH >> 8, WIDTH & 0xFF, HEIGHT >> 8, HEIGHT & 0xFF,
                         self.packet_size >> 8, self.packet_size & 0xFF, self.battery])
        return bytes([HEADER_RSP, CMD_QUERY_INFO]) + payload + bytes([FOOTER_RSP])

    def per_packet_delay(self) -> float:
        packets = (FRAME_BYTES + self.packet_size - 1) // self.packet_size
        return max(0.0, self.transfer_sec) / packets


def sim_from_env() -> SimulatedPanel:
    seconds = float(os.environ.get("CHAOTIC_EINK_DRY_RUN_SEND_SEC", "3") or 3)
    return SimulatedPanel(transfer_sec=seconds)


class _SimDevice:
    def __init__(self, address: str, name: str, rssi: int):
        self.address, self.name, self.rssi, self.details = address, name, rssi, {}


class _SimAdvertisement:
    def __init__(self, panel: SimulatedPanel):
        self.local_name = panel.name
        self.service_uuids = [SERVICE_UUID.lower()]
        self.manufacturer_data = {0x0A0B: panel.device_info_frame()}
        self.rssi = panel.rssi
        self.tx_power = -60


def make_sim_classes(panel: SimulatedPanel, tap: Optional[FrameAssembler]):
    class SimBleakClient:
        def __init__(self, target, timeout: float = 10.0, **_kw):
            self.address = getattr(target, "address", target)
            self._connected = False
            self._notify: dict[str, Callable] = {}

        @property
        def is_connected(self) -> bool:
            return self._connected

        async def connect(self, **_kw) -> bool:
            await asyncio.sleep(0)
            if not panel.reachable or str(self.address).upper() != panel.address:
                raise RuntimeError(f"Device with address {self.address} was not found (simulated)")
            self._connected = True
            panel.connections += 1
            return True

        async def disconnect(self) -> bool:
            self._connected = False
            return True

        async def __aenter__(self):
            await self.connect()
            return self

        async def __aexit__(self, *exc):
            await self.disconnect()

        async def start_notify(self, uuid, callback, **_kw) -> None:
            self._notify[str(uuid).upper()] = callback

        async def stop_notify(self, uuid) -> None:
            self._notify.pop(str(uuid).upper(), None)

        def _reply(self, data: bytes) -> None:
            callback = self._notify.get(NOTIFY_UUID)
            if callback is not None:
                callback(None, bytearray(data))

        async def write_gatt_char(self, uuid, data, response: bool | None = None) -> None:
            if not self._connected:
                raise RuntimeError("Not connected (simulated)")
            packet = bytes(data)
            if len(packet) >= 4 and packet[0] == HEADER_CMD and packet[1] == CMD_QUERY_INFO:
                await asyncio.sleep(0)
                self._reply(panel.device_info_frame())
                return
            if len(packet) >= 6 and packet[0] == HEADER_CMD and packet[1] == CMD_SEND_DATA:
                delay = panel.per_packet_delay()
                await asyncio.sleep(delay)
                if tap is not None and tap.feed(packet, {"transport": "sim"}):
                    panel.frames += 1
                self._reply(bytes([HEADER_RSP, CMD_SEND_DATA, 0x00, FOOTER_RSP]))
                return
            panel.log.append(packet.hex())

    class SimBleakScanner:
        @staticmethod
        async def discover(timeout: float = 5.0, return_adv: bool = False, **_kw):
            await asyncio.sleep(min(0.05, timeout))
            if not panel.reachable:
                return {} if return_adv else []
            device = _SimDevice(panel.address, panel.name, panel.rssi)
            if return_adv:
                return {panel.address: (device, _SimAdvertisement(panel))}
            return [device]

        @staticmethod
        async def find_device_by_address(address: str, timeout: float = 10.0, **_kw):
            await asyncio.sleep(0)
            if panel.reachable and str(address).upper() == panel.address:
                return _SimDevice(panel.address, panel.name, panel.rssi)
            return None

    class _Manager:
        _properties: dict = {}

    async def get_global_bluez_manager():
        return _Manager()

    return SimBleakClient, SimBleakScanner, get_global_bluez_manager


class StandbyError(RuntimeError):
    pass


def make_blocked_classes():
    class BlockedClient:
        def __init__(self, target, timeout: float = 10.0, **_kw):
            self.address = getattr(target, "address", target)
            self.is_connected = False

        async def connect(self, **_kw):
            raise StandbyError("Chaotic E-Ink is in standby: Bluetooth is suppressed")

        async def disconnect(self):
            return True

        async def __aenter__(self):
            await self.connect()

        async def __aexit__(self, *exc):
            return None

    class BlockedScanner:
        @staticmethod
        async def discover(timeout: float = 5.0, return_adv: bool = False, **_kw):
            return {} if return_adv else []

        @staticmethod
        async def find_device_by_address(address: str, timeout: float = 10.0, **_kw):
            return None

    class _Manager:
        _properties: dict = {}

    async def get_global_bluez_manager():
        return _Manager()

    return BlockedClient, BlockedScanner, get_global_bluez_manager


class SendOptions:
    """Fast send: display-data packets go out as GATT write-WITHOUT-response.

    Measured live: 360 packets x ~18 ms with write-response (~6.5 s) vs ~1.2 s at a 3 ms gap,
    frames clean.  After the last packet we wait ``drain_sec`` so BlueZ flushes its queue
    before upstream disconnects (the firmware draws the frame on disconnect).  Any failed
    no-ack write falls back to acknowledged writes for ``fallback_sec``.
    """

    def __init__(self, enabled: bool = False, gap_ms: float = 3.0, drain_sec: float = 0.3,
                 fallback_sec: float = 600.0):
        self.enabled, self.gap_ms, self.drain_sec, self.fallback_sec = enabled, gap_ms, drain_sec, fallback_sec
        self.fallback_until = 0.0
        self.fast_frames = 0
        self.fallbacks = 0

    @property
    def active(self) -> bool:
        return self.enabled and time.monotonic() >= self.fallback_until

    def describe(self) -> dict:
        return {"enabled": self.enabled, "active": self.active, "gap_ms": self.gap_ms,
                "fast_frames": self.fast_frames, "fallbacks": self.fallbacks}


# The firmware draws a frame AFTER the link closes (black flash + redraw, a few seconds).
# Reconnecting during that redraw interrupts the waveform: LIVE 2026-11-14, back-to-back
# frames (fast mode, test tools) left the glass progressively darker and ghosted.  Every
# connect therefore waits until REFRESH_SETTLE_SEC after the previous disconnect.
REFRESH_SETTLE_SEC = 6.0
_LINK = {"last_disconnect": 0.0, "settle_waits": 0}


async def wait_for_panel_refresh(settle_sec: float | None = None) -> float:
    settle = REFRESH_SETTLE_SEC if settle_sec is None else settle_sec
    wait = _LINK["last_disconnect"] + settle - time.monotonic()
    if wait > 0:
        _LINK["settle_waits"] += 1
        await asyncio.sleep(wait)
        return wait
    return 0.0


def _is_data_packet(data: bytes) -> bool:
    return len(data) > 5 and data[0] == HEADER_CMD and data[1] == CMD_SEND_DATA and data[-1] == FOOTER_CMD


def make_recording_client(base, tap: FrameAssembler, send: SendOptions | None = None):
    """Subclass the real bleak client; display-data writes are observed (and, with
    ``send.active``, sent without response)."""

    class RecordingBleakClient(base):  # type: ignore[misc, valid-type]
        async def connect(self, *args, **kwargs):
            await wait_for_panel_refresh()          # never cut the previous frame's redraw short
            return await super().connect(*args, **kwargs)

        async def disconnect(self, *args, **kwargs):
            try:
                return await super().disconnect(*args, **kwargs)
            finally:
                _LINK["last_disconnect"] = time.monotonic()

        async def __aenter__(self):
            await self.connect()
            return self

        async def __aexit__(self, *exc):
            await self.disconnect()

        async def write_gatt_char(self, char_specifier, data, response=None):
            raw = bytes(data)
            fast = send is not None and send.active and _is_data_packet(raw)
            if fast:
                try:
                    result = await super().write_gatt_char(char_specifier, data, response=False)
                except BaseException:
                    send.fallback_until = time.monotonic() + send.fallback_sec
                    send.fallbacks += 1
                    raise
                payload = len(raw) - 5
                index = (raw[2] << 8) | raw[3]
                if index + 1 >= -(-FRAME_BYTES // payload):        # last packet of the frame
                    send.fast_frames += 1
                    await asyncio.sleep(send.drain_sec)
                elif send.gap_ms:
                    await asyncio.sleep(send.gap_ms / 1000.0)
            else:
                result = await super().write_gatt_char(char_specifier, data, response=response)
            try:
                tap.feed(raw, {"transport": "ble"})
            except Exception:  # noqa: BLE001 -- the tap must never break a real transfer
                pass
            return result

    RecordingBleakClient.__name__ = "RecordingBleakClient"
    return RecordingBleakClient


class ConnectionPool:
    """Keeps ONE BLE link to the panel open between frames.

    DISABLED BY DEFAULT: the panel firmware only draws a received frame when the link
    disconnects, so a held link delivers frames that never appear.  Kept (off) for the
    E-Ink game/stream work, where an explicit "apply" trigger would replace disconnect.

    Upstream opens a fresh ``BleakClient`` per frame and disconnects afterwards: measured
    2.6-6.4 s connect + ~3 s disconnect on top of ~7 s of packets.  The pooled client below
    keeps upstream's code path byte-for-byte (it still calls connect/disconnect), but
    ``connect`` reuses a healthy open link and ``disconnect`` keeps it, unless any call on
    the link failed (then it really disconnects, so upstream's retry/recovery still works).
    The link closes after ``idle_sec`` without use, on mode changes and on ``close_now``.
    """

    def __init__(self, idle_sec: float = KEEP_CONNECTED_IDLE_SEC):
        self.idle_sec = idle_sec
        self.enabled = False
        self.client = None          # the real (recording) bleak client
        self.key = None
        self.healthy = True
        self.in_use = 0
        self.last_used = 0.0
        self.reused = 0
        self.opened = 0
        self._idle_handle = None

    def describe(self) -> dict:
        return {"enabled": self.enabled, "connected": bool(self.client is not None and self.client.is_connected),
                "idle_sec": self.idle_sec, "opened": self.opened, "reused": self.reused}

    async def _really_close(self, settle: float = 0.0) -> None:
        client, self.client, self.key = self.client, None, None
        self.healthy = True
        if client is not None:
            try:
                if client.is_connected:
                    await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            if settle:
                await asyncio.sleep(settle)

    async def close_now(self) -> None:
        if self._idle_handle is not None:
            self._idle_handle.cancel()
            self._idle_handle = None
        await self._really_close()

    def _arm_idle(self) -> None:
        if self._idle_handle is not None:
            self._idle_handle.cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._idle_handle = loop.call_later(self.idle_sec, lambda: loop.create_task(self._idle_check()))

    async def _idle_check(self) -> None:
        if self.in_use == 0 and time.monotonic() - self.last_used >= self.idle_sec - 0.5:
            await self._really_close()


def make_pooled_client(base_client_cls, pool: ConnectionPool, settle_sec: float):
    """A BleakClient look-alike whose connect/disconnect go through ``pool``."""

    class PooledBleakClient:
        def __init__(self, target, *args, **kwargs):
            self._target, self._args, self._kwargs = target, args, kwargs
            self._key = str(getattr(target, "address", target)).upper()
            self._client = None

        async def connect(self, **kwargs):
            pool.in_use += 1
            if (pool.enabled and pool.client is not None and pool.key == self._key and pool.healthy
                    and pool.client.is_connected):
                self._client = pool.client
                pool.reused += 1
                return True
            await pool._really_close(settle_sec if pool.client is not None else 0.0)
            client = base_client_cls(self._target, *self._args, **self._kwargs)
            try:
                await client.connect(**kwargs)
            except BaseException:
                pool.in_use -= 1
                raise
            pool.client, pool.key, pool.healthy = client, self._key, True
            pool.opened += 1
            self._client = client
            return True

        async def disconnect(self):
            if self._client is None:
                return True
            self._client = None
            pool.in_use = max(0, pool.in_use - 1)
            pool.last_used = time.monotonic()
            if not pool.enabled or not pool.healthy:
                await pool._really_close(settle_sec)
            else:
                pool._arm_idle()
            return True

        @property
        def is_connected(self) -> bool:
            return bool(self._client is not None and self._client.is_connected)

        async def __aenter__(self):
            await self.connect()
            return self

        async def __aexit__(self, *exc):
            if exc and exc[0] is not None:
                pool.healthy = False
            await self.disconnect()

        def __getattr__(self, name):
            if self._client is None:
                raise AttributeError(name)
            attr = getattr(self._client, name)
            if not asyncio.iscoroutinefunction(attr):
                return attr

            async def guarded(*args, **kwargs):
                try:
                    return await attr(*args, **kwargs)
                except BaseException:
                    pool.healthy = False      # any failed call -> really disconnect at the end
                    raise
            return guarded

    PooledBleakClient.__name__ = "PooledBleakClient"
    return PooledBleakClient


class Transport:
    """Owns which radio implementation ``main`` sees.  Modes: real | sim | blocked."""

    def __init__(self, main, sink: FrameSink, *, panel: SimulatedPanel | None = None):
        self.main = main
        self.tap = FrameAssembler(sink)
        self.panel = panel or sim_from_env()
        self.originals = (main.BleakClient, main.BleakScanner, main.get_global_bluez_manager)
        self.mode = "real"
        self.changed_at = time.time()
        self.pool = ConnectionPool()
        self.send = SendOptions()
        self._settle_default = getattr(main, "BLE_DISCONNECT_SETTLE_SEC", 0.8)

    def configure_pool(self, enabled: bool, idle_sec: float | None = None) -> None:
        self.pool.enabled = bool(enabled)
        if idle_sec:
            self.pool.idle_sec = float(idle_sec)
        if self.mode == "real":
            self.set_mode("real")   # re-install the right client class

    def set_mode(self, mode: str) -> None:
        if mode == "sim":
            client, scanner, manager = make_sim_classes(self.panel, self.tap)
        elif mode == "blocked":
            client, scanner, manager = make_blocked_classes()
        elif mode == "real":
            base, scanner, manager = self.originals
            client = make_recording_client(base, self.tap, self.send)
            if self.pool.enabled:
                client = make_pooled_client(client, self.pool, self._settle_default)
        else:
            raise ValueError(f"unknown transport mode {mode!r}")
        if mode != "real" or not self.pool.enabled:
            self._drop_pool()
        self.main.BleakClient, self.main.BleakScanner, self.main.get_global_bluez_manager = client, scanner, manager
        # upstream sleeps BLE_DISCONNECT_SETTLE_SEC after every per-frame disconnect; with the
        # pool the link is kept, so that settle is skipped (the pool settles when it truly closes)
        if hasattr(self.main, "BLE_DISCONNECT_SETTLE_SEC"):
            self.main.BLE_DISCONNECT_SETTLE_SEC = 0.0 if (mode == "real" and self.pool.enabled) else self._settle_default
        self.mode = mode
        self.changed_at = time.time()
        self.tap.reset()

    def _drop_pool(self) -> None:
        if self.pool.client is None:
            return
        try:
            asyncio.get_running_loop().create_task(self.pool.close_now())
        except RuntimeError:
            pass

    @property
    def radio_allowed(self) -> bool:
        return self.mode == "real"

    def describe(self) -> dict:
        out = {"mode": self.mode, "since": self.changed_at, "capabilities": dict(CAPABILITIES),
               "keep_connected": self.pool.describe(), "fast_send": self.send.describe(),
               "refresh_settle": {"sec": REFRESH_SETTLE_SEC, "waits": _LINK["settle_waits"]}}
        if self.mode == "sim":
            out["simulated_panel"] = {"address": self.panel.address, "battery": self.panel.battery,
                                      "frames": self.panel.frames, "transfer_sec": self.panel.transfer_sec}
        return out
