# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Hardware controller: one serial worker thread owns every byte sent to the panel.

Pipeline for content: frames -> power guard -> palette -> GIF (size budget) ->
dedupe (SHA-256) -> rate limit (coalescing, latest wins) -> ``upload_gif``.

Safety rules that hold regardless of config:
* brightness stays within the panel's 0–100 range. In USB port mode the slider scales to
  the stock 30 (weak) or 80 (strong) maximum; in full range it maps directly;
* the factory-test command (01/F0) is never built here;
* animations brighter than mean channel 72 run at <= 8 fps; on a weak supply every frame
  lasts >= 250 ms; bright static frames are dimmed to ``safety.max_mean_static``.

While the daemon may not own the port (shadow mode) everything still renders into
``self.current`` so previews, the UI and MCP keep working; nothing is written.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from ..gfx.canvas import Canvas
from ..gfx.gif import GifFrame, encode_gif, encode_panel_still, repaint_variant
from ..gfx.quantize import quantize
from ..protocol import dy_frame
from ..protocol.transport import TransportError
from . import log

LOG = log.get("hw")

HW_BRIGHTNESS_MAX = 100
CAP = {"weak": 30, "strong": 80}
GIF_LIMIT = 32768
BRIGHT_ANIM_MEAN = 72
BRIGHT_ANIM_MIN_DELAY_MS = 125     # 8 fps
WEAK_MIN_DELAY_MS = 250
FIRST_FRAME_BRIGHTNESS = 5


def hw_brightness(percent: int, supply: str, brightness_range: str = "port") -> int:
    pct = max(0, min(HW_BRIGHTNESS_MAX, int(percent)))
    if brightness_range == "full" or pct == 0:
        return pct
    cap = CAP.get(supply, CAP["weak"])
    return max(5, min(cap, round(pct * cap / 100)))


def guarded_brightness_frame(value: int) -> bytes:
    """The only place a brightness frame is built; refuses anything above the ceiling."""
    if not 0 <= int(value) <= HW_BRIGHTNESS_MAX:
        raise ValueError(f"brightness byte {value} exceeds the hard ceiling {HW_BRIGHTNESS_MAX}")
    return dy_frame.build_brightness(int(value))


@dataclass
class Content:
    frames: list[Canvas]
    delays_ms: list[int]
    label: str = ""
    loop: bool = True

    @classmethod
    def still(cls, canvas: Canvas, label: str = "") -> "Content":
        return cls([canvas], [0], label)

    @property
    def animated(self) -> bool:
        return len(self.frames) > 1


@dataclass
class EncodeReport:
    gif: bytes
    frames: int
    bytes: int
    palette: int
    changes: list[str] = field(default_factory=list)


def apply_power_guard(content: Content, supply: str, max_mean_static: int) -> tuple[Content, list[str]]:
    changes: list[str] = []
    frames = [f.copy() for f in content.frames]
    delays = list(content.delays_ms)
    if len(frames) == 1:
        if frames[0].scale_to_mean(max_mean_static):
            changes.append(f"static frame dimmed to mean {max_mean_static}")
        return Content(frames, delays, content.label, content.loop), changes
    mean = max(f.mean_channel() for f in frames)
    floor = 0
    if mean > BRIGHT_ANIM_MEAN:
        floor = BRIGHT_ANIM_MIN_DELAY_MS
    if supply != "strong":
        floor = max(floor, WEAK_MIN_DELAY_MS)
    if floor and any(d < floor for d in delays):
        delays = [max(d, floor) for d in delays]
        changes.append(f"frame delay raised to >= {floor} ms (power guard)")
    return Content(frames, delays, content.label, content.loop), changes


def encode_content(content: Content, limit: int = GIF_LIMIT) -> EncodeReport:
    frames, delays = list(content.frames), list(content.delays_ms)
    changes: list[str] = []
    while True:
        q, pal = quantize(frames)
        images = [GifFrame(f, d) for f, d in zip(q, delays)]
        if content.label == "system" and len(images) == 1:
            data = encode_panel_still(q[0])
            if len(data) > limit:
                changes.append(f"dashboard still needs {len(data)} bytes; using compact encoding")
                data = encode_gif(images, pal, loop=content.loop, fixed_width=True)
                if len(data) > limit:
                    data = encode_gif(images, pal, loop=content.loop)
        else:
            data = encode_gif(images, pal, loop=content.loop)
        if len(data) <= limit or len(frames) == 1:
            break
        # halve the frame count, keeping total duration
        frames = frames[::2]
        delays = [d * 2 for d in delays[::2]]
        changes.append(f"frames reduced to {len(frames)} to fit {limit} bytes")
    if len(data) > limit:
        raise ValueError(f"GIF is {len(data)} bytes even as a single frame (limit {limit})")
    return EncodeReport(data, len(frames), len(data), len(pal), changes)


@dataclass
class HwState:
    connected: bool = False
    port: str | None = None
    bus_port: str | None = None
    supply_detected: str = "weak"
    shadow: bool = True
    shadow_reason: str = "not started"
    sleeping: bool = False
    last_upload: dict | None = None
    last_error: str | None = None
    uploads: int = 0
    skipped_duplicates: int = 0
    last_hw_brightness: int | None = None


def usb_identity(port: str | None) -> str | None:
    """'bus:dev' of the USB device behind a tty (changes on every re-plug); None for non-USB/pty."""
    if not port:
        return None
    try:
        node = Path(os.path.realpath(f"/sys/class/tty/{os.path.basename(os.path.realpath(port))}/device"))
    except OSError:
        return None
    for d in [node, *node.parents][:6]:
        try:
            return f"{(d / 'busnum').read_text().strip()}:{(d / 'devnum').read_text().strip()}"
        except OSError:
            continue
    return None


class HardwareController:
    """``connector()`` returns ``(transport, port_info)`` or raises; it embodies the ownership gate."""

    def __init__(self, connector: Callable[[], tuple[object, dict]], settings: Callable[[], dict],
                 events=None, clock: Callable[[], float] = time.monotonic,
                 retry_disconnected_s: float = 1.0, check_connected_s: float = 15.0,
                 identify: Callable[[str | None], str | None] = usb_identity) -> None:
        self.connector = connector
        self.identify = identify
        self._identity: str | None = None
        self.settings = settings
        self.events = events
        self.clock = clock
        self.retry_disconnected_s = retry_disconnected_s
        self.check_connected_s = check_connected_s
        self.state = HwState()
        self.power = True
        self.brightness = 100
        self.supply_mode = "auto"
        self.brightness_range = settings().get("brightness_range", "port")
        self.current: Content | None = None
        self.current_gif: EncodeReport | None = None
        self._transport = None
        self._port_info: dict = {}
        self._cv = threading.Condition()
        self._pending = False
        self._repaint = False
        self._commands: list[tuple[str, object]] = []
        self._last_sent_sha: str | None = None
        self._last_upload_t = -1e9
        self._last_try = -1e9
        self._last_check = 0.0
        self._stop = False
        self._held = False   # explicit disconnect: do not auto-reconnect
        self.dim_next_connect = False   # take-over: first brightness byte is FIRST_FRAME_BRIGHTNESS
        self.on_connected: list = []    # called on the worker after a successful connect + restore
        self._thread: threading.Thread | None = None
        self.on_tick: list[Callable[[], None]] = []   # e.g. lock refresh

    # ---- public API (thread-safe) --------------------------------------------------------
    @property
    def supply(self) -> str:
        if self.supply_mode in ("weak", "strong"):
            return self.supply_mode
        return self.state.supply_detected

    def _brightness_level(self) -> int:
        return hw_brightness(self.brightness, self.supply, self.brightness_range)

    def hw_byte(self) -> int:
        return self._brightness_level() if self.power else 0

    def show(self, content: Content, force: bool = False) -> EncodeReport:
        s = self.settings()
        guarded, changes = apply_power_guard(content, self.supply, s.get("safety", {}).get("max_mean_static", 160))
        report = encode_content(guarded, s.get("safety", {}).get("max_gif_bytes", GIF_LIMIT))
        report.changes = changes + report.changes
        with self._cv:
            self.current = guarded
            self.current_gif = report
            self._pending = True
            self._repaint |= force
            self._cv.notify_all()
        return report

    def set_power(self, on: bool) -> None:
        with self._cv:
            self.power = bool(on)
            self._commands.append(("power", None))
            self._cv.notify_all()

    def set_brightness(self, percent: int) -> int:
        with self._cv:
            self.brightness = max(0, min(100, int(percent)))
            self._commands.append(("brightness", None))
            self._cv.notify_all()
        return self.hw_byte()

    def set_brightness_range(self, mode: str) -> None:
        with self._cv:
            if mode == self.brightness_range:
                return
            self.brightness_range = mode
            self._commands.append(("brightness", None))
            self._cv.notify_all()

    def set_supply_mode(self, mode: str) -> None:
        with self._cv:
            self.supply_mode = mode
            self._commands.append(("brightness", None))
            self._cv.notify_all()

    def set_sleeping(self, sleeping: bool) -> None:
        """Blank for sleep/shutdown without touching saved settings; restore on wake."""
        with self._cv:
            self.state.sleeping = bool(sleeping)
            self._commands.append(("sleep" if sleeping else "wake", None))
            self._cv.notify_all()

    def disconnect(self, reason: str = "requested") -> None:
        with self._cv:
            self._commands.append(("disconnect", reason))
            self._cv.notify_all()

    def reconnect_now(self) -> None:
        with self._cv:
            self._last_try = -1e9
            self._held = False
            self._cv.notify_all()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="serial-worker", daemon=True)
        self._thread.start()

    def stop(self, blank: bool = True, timeout: float = 4.0) -> None:
        with self._cv:
            if blank:
                self._commands.append(("blank_and_close", None))
            self._stop = True
            self._cv.notify_all()
        if self._thread:
            self._thread.join(timeout)

    def run_sync(self, fn: Callable[[], object], timeout: float = 10.0):
        """Run ``fn`` on the worker thread (used by take-over's first-frame sequence)."""
        box: dict = {}
        done = threading.Event()
        with self._cv:
            self._commands.append(("call", (fn, box, done)))
            self._cv.notify_all()
        if not done.wait(timeout):
            raise TimeoutError("hardware worker did not answer")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def snapshot(self) -> dict:
        st = self.state
        return {
            "connected": st.connected, "port": st.port, "bus_port": st.bus_port,
            "supply_mode": self.supply, "supply_setting": self.supply_mode, "shadow": st.shadow,
            "shadow_reason": st.shadow_reason if st.shadow else None, "power": self.power,
            "brightness": self.brightness, "hw_brightness": self.hw_byte(), "sleeping": st.sleeping,
            "last_sent_hw_brightness": st.last_hw_brightness,
            "last_upload": st.last_upload, "last_error": st.last_error, "uploads": st.uploads,
            "skipped_duplicates": st.skipped_duplicates,
        }

    # ---- worker -----------------------------------------------------------------------------
    def _emit(self, type_: str, **data) -> None:
        if self.events is not None:
            self.events.publish(type_, data)

    def _run(self) -> None:
        while True:
            with self._cv:
                if self._stop and not self._commands:
                    break
                self._cv.wait(timeout=0.25)
                commands, self._commands = self._commands, []
                pending = self._pending
            for cmd, arg in commands:
                self._do(cmd, arg)
            if self._stop:
                continue   # the top of the loop drains commands queued by stop() before exiting
            now = self.clock()
            if not self.state.connected and not self._held and now - self._last_try >= self.retry_disconnected_s:
                self._last_try = now
                self._try_connect()
            elif self.state.connected and now - self._last_check >= self.check_connected_s:
                self._last_check = now
                self._health_check()
            for cb in self.on_tick:
                try:
                    cb()
                except Exception as exc:  # pragma: no cover
                    LOG.warning("tick callback failed: %s", exc)
            if pending and self.state.connected and not self.state.sleeping:
                self._maybe_upload()
        self._close()

    def _do(self, cmd: str, arg) -> None:
        try:
            if cmd == "power" and self.state.connected and not self.state.sleeping:
                self._exchange(dy_frame.build_screen_power(self.power))
            elif cmd == "brightness" and self.state.connected and not self.state.sleeping:
                self._send_brightness()
            elif cmd == "sleep" and self.state.connected:
                self._exchange(dy_frame.build_screen_power(False))
            elif cmd == "wake" and self.state.connected:
                self._restore()
            elif cmd == "disconnect":
                self._held = True
                self._close(reason=str(arg))
            elif cmd == "blank_and_close":
                if self.state.connected:
                    try:
                        self._exchange(dy_frame.build_screen_power(False))
                    except Exception:
                        pass
                self._close(reason="stopping")
            elif cmd == "call":
                fn, box, done = arg
                try:
                    box["value"] = fn()
                except BaseException as exc:
                    box["error"] = exc
                finally:
                    done.set()
        except (TransportError, OSError) as exc:
            self._lost(exc)

    def _exchange(self, frame: bytes):
        if self._transport is None:
            raise TransportError("not connected")
        return self._transport.exchange(frame)

    def _send(self, frame: bytes) -> None:
        """Unacknowledged write (the firmware never replies to brightness)."""
        if self._transport is None:
            raise TransportError("not connected")
        send = getattr(self._transport, "send", None)
        if callable(send):
            send(frame)
        else:  # test doubles without send(): fall back to exchange
            self._transport.exchange(frame)

    def _send_brightness(self) -> None:
        value = self._brightness_level()
        self._send(guarded_brightness_frame(value))
        self.state.last_hw_brightness = value

    def _try_connect(self) -> None:
        try:
            transport, info = self.connector()
        except Exception as exc:  # ownership refusal, no device, EBUSY ...
            reason = str(exc)
            if self.state.shadow_reason != reason:
                LOG.info("shadow mode: %s", reason)
                self._emit("hw_shadow", reason=reason)
            self.state.shadow = True
            self.state.shadow_reason = reason
            return
        self._transport = transport
        self._port_info = info or {}
        st = self.state
        st.connected, st.shadow, st.shadow_reason = True, False, ""
        st.port = self._port_info.get("device")
        st.bus_port = self._port_info.get("bus_port")
        st.supply_detected = self._port_info.get("supply", "weak")
        self._last_check = self.clock()
        self._identity = self.identify(st.port)
        LOG.info("connected to %s%s", st.port, f" (usb {self._identity})" if self._identity else "")
        self._emit("hw_connected", port=st.port)
        try:
            self._restore()
        except (TransportError, OSError) as exc:
            self._lost(exc)
            return
        for cb in list(self.on_connected):
            try:
                cb()
            except Exception as exc:  # pragma: no cover
                LOG.warning("on_connected callback failed: %s", exc)

    def _restore(self) -> None:
        """Reconnect / wake sequence: power, brightness, current frame (stock serial_reconnect)."""
        self._exchange(dy_frame.build_screen_power(self.power))
        if self.dim_next_connect:
            self.dim_next_connect = False
            self._send(guarded_brightness_frame(FIRST_FRAME_BRIGHTNESS))
            self.state.last_hw_brightness = FIRST_FRAME_BRIGHTNESS
            return   # the take-over sequence shows its test frame, then sets the real brightness
        self._send_brightness()
        self._last_sent_sha = None
        with self._cv:
            self._pending = self.current is not None
            self._repaint = True

    def _health_check(self) -> None:
        port = self.state.port
        if port and not os.path.exists(port):
            self._lost(TransportError(f"{port} disappeared"))
            return
        # a fast unplug/replug between two checks leaves the same path but a new USB device: our
        # handle is dead even though nothing failed yet (e.g. the screen is asleep, no uploads)
        if self._identity is not None:
            now_id = self.identify(port)
            if now_id is not None and now_id != self._identity:
                self._lost(TransportError(f"{port} was re-plugged (usb {self._identity} -> {now_id})"))

    def _maybe_upload(self) -> None:
        min_gap = self.settings().get("min_upload_interval_ms", 250) / 1000.0
        if self.clock() - self._last_upload_t < min_gap:
            return
        with self._cv:
            if not self._pending:
                return
            report = self.current_gif
            label = self.current.label
            force = self._repaint
            self._pending = self._repaint = False
        sha = hashlib.sha256(report.gif).hexdigest()
        if sha == self._last_sent_sha and not force:
            self.state.skipped_duplicates += 1
            return
        t0 = time.monotonic()
        try:
            if force:
                self._transport.upload_gif(report.gif, cache_alternative=repaint_variant(report.gif))
            else:
                self._transport.upload_gif(report.gif)
        except (TransportError, OSError) as exc:
            with self._cv:
                self._pending = True
                self._repaint |= force
            self._lost(exc)
            return
        self._last_sent_sha = sha
        self._last_upload_t = self.clock()
        self.state.uploads += 1
        self.state.last_upload = {"at": time.time(), "bytes": report.bytes, "frames": report.frames,
                                  "label": label,
                                  "ms": round((time.monotonic() - t0) * 1000), "sha256": sha[:16]}
        self.state.last_error = None
        self._emit("hw_upload", **self.state.last_upload)

    def _lost(self, exc: Exception) -> None:
        LOG.warning("panel link lost: %s", exc)
        self.state.last_error = str(exc)
        self._emit("hw_disconnected", error=str(exc))
        self._close(reason=f"link lost: {exc}")

    def _close(self, reason: str = "closed") -> None:
        t, self._transport = self._transport, None
        if t is not None:
            try:
                t.close()
            except Exception:
                pass
            closer = self._port_info.get("on_close")
            if callable(closer):
                closer()
        self.state.connected = False
        self.state.last_hw_brightness = None
        self.state.shadow = True
        self.state.shadow_reason = reason
