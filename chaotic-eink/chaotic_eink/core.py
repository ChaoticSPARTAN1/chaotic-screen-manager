# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Portions derived from JSAUX-E-INK 1.2 (deaac85), MIT, Copyright (c) 2026 JSAUX; licence text in chaotic-eink/NOTICE.md
"""``ChaoticCore``: upstream's ``EInkCore`` plus everything Chaotic adds.

Built by ``make_core_class(main)`` because the base class only exists after the
vendored ``main`` has been imported through ``shim.bootstrap``.  Overrides are thin
and named after the upstream method they wrap; the contract test checks every one of
those names still exists upstream.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import copy
import hashlib
import io
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import __version__, config as config_mod, frames, game, health, paths, screens
from .refresh import (LIVE_SEC, RefreshPolicy, bucket, fast_due, fast_idle_backoff, fast_minute_turned,
                      offset_in_bucket, scheduled_due)
from .transport import Transport

LOG = logging.getLogger("chaotic-eink.core")

# Set while a preview render runs: sends are captured, saves and emits are suppressed.
PREVIEW: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("chaotic_preview", default=None)
# Set by our own internal callers that must not clear an active Chaotic screen.
INTERNAL: contextvars.ContextVar[bool] = contextvars.ContextVar("chaotic_internal", default=False)
# Describes the send in progress for the frame tap (target, render mode, origin).
SENDING: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("chaotic_sending", default=None)
# Set while the splash is rendered/sent: the splash is the brand, so no corner mark.
NO_BRAND: contextvars.ContextVar[bool] = contextvars.ContextVar("chaotic_no_brand", default=False)
SPLASH_HOLD_SEC = 4.0        # after the splash transfer completes, before the real screen
SPLASH_CONNECT_WAIT_SEC = 120

STOCK_TARGET_SETTERS = ("send_dashboard", "send_clock", "send_weather", "send_deck_status", "send_module",
                        "send_image", "send_custom_file", "send_next_custom_file",
                        "send_next_photo_frame_file", "set_mode")
WATCHDOG_TICK = 30.0
WATCHDOG_PERIOD = 300.0
RESUME_JUMP = 90.0
INTERLOCK_PERIOD = 60.0
ATTENTION_FRAME_SEC = 60.0
CUSTOM_PUSH_KEEP = 6
# Standby (another daemon owns the panel): the 0.2 s scheduler is parked and renders a
# suppressed frame at most this often, so "what would be on the panel" stays current.
STANDBY_RECHECK_SEC = 60.0
BASE64_LIMIT = 1024 * 1024


PIXEL_OP_URL = "http://127.0.0.1:39152/v1/op/"
# render_payload key: a Chaotic frame's image before the battery icon (see ChaoticCore._chaotic_frame).
CHAOTIC_BASE = "_chaotic_base"
AGENT_MODULE_ID = 7          # upstream's AI Agent module (main.AGENT_MODULE_ID)


def _is_agent_module_frame(mode, payload) -> bool:
    """A frame of the stock AI Agent module (its clock sits in the status-row badge slot)."""
    if mode != "module" or not isinstance(payload, dict):
        return False
    try:
        return int(payload.get("module_id")) == AGENT_MODULE_ID
    except (TypeError, ValueError):
        return False


def _album_view(photo: dict) -> dict:
    """A photo as the album manager shows it: + effective values and the E-Ink framing in use."""
    from . import albums
    photo["effective"] = albums.effective(photo)
    photo["frame"] = albums.frame_for(photo, photo["effective"], albums.EINK_W, albums.EINK_H - albums.STATUS_H)
    photo["manual"] = sorted((photo.get("adjust") or {}).keys())
    return photo


def make_core_class(main):
    Base = main.EInkCore

    class ChaoticCore(Base):
        # -- construction ----------------------------------------------------------
        def chaotic_setup(self, *, dry_run: bool, owner: bool, transport: Transport | None = None) -> None:
            self.chaotic_dry_run = dry_run
            self.chaotic_owner = owner
            self.chaotic_started_at = time.time()
            self.cfg = config_mod.load()
            self.transport = transport or Transport(main, self._on_frame)
            self.standby_reason = ""
            self.badge = {"state": None, "provider": ""}
            self.jobs = None      # set by the daemon
            self.events = None    # set by the daemon
            self.bridge = None    # set by the daemon
            self.publish_control_state = None  # set by the daemon (async callable)
            self._chaotic_tasks: list[asyncio.Task] = []
            self._chaotic_last_sent: dict[str, datetime] = {}
            self._chaotic_last_finished_mono: Optional[float] = None
            self._chaotic_last_input: Optional[bytes] = None
            self._chaotic_fast_counter = 0
            self._chaotic_fast_identical = 0      # identical fast frames in a row (back-off)
            self._chaotic_fast_target: Optional[str] = None
            self._chaotic_fast_renders = 0        # fast renders started (observability/tests)
            self._chaotic_fast_render_minute: Optional[int] = None  # wall-clock minute of the last fast render
            self._chaotic_badge_dirty = False
            self._chaotic_badge_on_panel: dict = {"state": None, "provider": ""}  # badge in the last sent frame
            self._chaotic_badge_task: Optional[asyncio.Task] = None
            self._chaotic_last_badge_push = 0.0
            self._chaotic_stale_refresh_at = 0.0
            self._chaotic_attention_task: Optional[asyncio.Task] = None
            self._chaotic_game_target: Optional[dict] = None
            self._chaotic_standby_render_mono: Optional[float] = None  # last parked re-check render
            self._chaotic_standby_renders = 0     # scheduler renders queued in standby (observability/tests)
            self._chaotic_suppressed_key: Optional[tuple] = None  # (sha256, reason) of suppressed_frame.png
            self.game_watch = game.GameWatch(main._find_running_steam_game)
            self.refresh_policy = RefreshPolicy(lambda: self.cfg, main._target_refresh_cadence,
                                                lambda: self.game_watch.in_game, self._chaotic_cadence)
            if dry_run:
                self.transport.set_mode("sim")
            elif not owner:
                self.enter_standby("Chaotic does not own the panel (no OWNER_CHAOTIC flag)")
            else:
                self.transport.set_mode("real")
            self._apply_keep_connected()
            self._install_save_guard()

        def _apply_keep_connected(self) -> None:
            r = self.cfg.get("refresh", {})
            self.transport.send.enabled = bool(r.get("fast_send", False))
            self.transport.send.gap_ms = float(r.get("fast_send_gap_ms", 3))
            self.transport.configure_pool(bool(r.get("keep_connected", False)),
                                          float(r.get("keep_connected_idle_sec", 75)))

        def _install_save_guard(self) -> None:
            if getattr(main._save_settings, "__chaotic_guard__", False):
                return
            original = main._save_settings

            def _save_settings(settings, *, changed_keys=None):
                if PREVIEW.get() is not None:
                    return None
                return original(settings, changed_keys=changed_keys)

            _save_settings.__chaotic_guard__ = True
            main._save_settings = _save_settings

        def _update_cfg(self, values: dict, **kw) -> dict:
            """An internal config write on the event loop: the shared theme file is not read here
            (only chaotic_get_config / chaotic_set_config do, in a worker thread), so ui.theme keeps
            the value last resolved."""
            old_ui = self.cfg.get("ui") if isinstance(getattr(self, "cfg", None), dict) else None
            cfg = config_mod.update(values, theme=False, **kw)
            if isinstance(old_ui, dict) and "theme" in old_ui:
                cfg["ui"] = {**cfg.get("ui", {}), "theme": old_ui["theme"]}
            self.cfg = cfg
            return cfg

        def reload_config(self, cfg: dict | None = None) -> dict:
            self.cfg = config_mod.load() if cfg is None else cfg
            if self.transport.mode == "real":
                self._apply_keep_connected()
            return self.cfg

        # -- standby / ownership ----------------------------------------------------
        @property
        def standby(self) -> bool:
            return bool(self.standby_reason)

        def enter_standby(self, reason: str) -> None:
            if self.chaotic_dry_run:
                return
            if not self.standby_reason:
                LOG.warning("entering standby: %s", reason)
            self.standby_reason = reason
            self.transport.set_mode("blocked")

        def leave_standby(self) -> None:
            if self.chaotic_dry_run or not self.standby_reason:
                return
            LOG.info("leaving standby")
            self.standby_reason = ""
            self._chaotic_standby_render_mono = None
            self._chaotic_fast_identical = 0  # next tick renders for real (last_sent was never set)
            self.transport.set_mode("real")
            self._ensure_reconnect_task()

        def _display_target_enabled(self) -> bool:
            if PREVIEW.get() is not None:
                return True  # previews render even with no panel configured
            return super()._display_target_enabled()

        def _radio_simulated_or_blocked(self) -> bool:
            return self.transport.mode != "real"

        # -- lifecycle --------------------------------------------------------------
        async def _main(self):
            await super()._main()
            self.apply_keep_alive()
            loop = asyncio.get_running_loop()
            self._chaotic_loop = loop
            self._chaotic_tasks.append(loop.create_task(self._watchdog_loop()))
            if not self.chaotic_dry_run:
                self._chaotic_tasks.append(loop.create_task(self._interlock_loop()))
            self._chaotic_tasks.append(loop.create_task(self._attention_loop()))
            self.game_watch.on_change(self._on_game_change)
            if os.environ.get("CHAOTIC_EINK_NO_GAME_WATCH") != "1":
                self.game_watch.start()
            if (not self.chaotic_dry_run or os.environ.get("CHAOTIC_EINK_SPLASH") == "1") \
                    and self.cfg.get("branding", {}).get("splash", True):
                self._chaotic_tasks.append(loop.create_task(self._splash_once()))

        async def _query_device_info(self, client, display):
            """Label the per-frame device-info reply 'query' for the raw battery log."""
            from . import battery as _battery
            with _battery.query_source():
                return await super()._query_device_info(client, display)

        async def _splash_once(self) -> bool:
            """Show the Chaotic splash once per daemon start, then the real screen."""
            deadline = time.monotonic() + SPLASH_CONNECT_WAIT_SEC
            while not (self._device_connected or self.chaotic_dry_run):
                if time.monotonic() >= deadline:
                    LOG.info("splash skipped: panel not connected within %ss", SPLASH_CONNECT_WAIT_SEC)
                    return False
                await asyncio.sleep(1.0)
            if self.standby:
                return False
            token = NO_BRAND.set(True)
            try:
                data, payload = await self._render_chaotic_frame("splash")
                ok = await self._send_prepared_bytes(data, render_mode="screen:splash", render_payload=payload)
            except Exception as error:  # noqa: BLE001 -- the splash must never break startup
                LOG.warning("splash failed: %s", error)
                return False
            finally:
                NO_BRAND.reset(token)
            LOG.info("splash shown (ok=%s)", ok)
            await asyncio.sleep(SPLASH_HOLD_SEC)
            if self._get_active_display_target() is not None:
                await self.rerender_current()
            return bool(ok)

        async def _unload(self):
            self.game_watch.stop()
            for task in self._chaotic_tasks + [t for t in (self._chaotic_badge_task, self._chaotic_attention_task) if t]:
                task.cancel()
            for task in self._chaotic_tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            if self.bridge is not None:
                self.bridge.shutdown()
            await super()._unload()

        # -- frame tap / send path --------------------------------------------------
        def _on_frame(self, data: bytes, meta: dict) -> None:
            context = SENDING.get() or {}
            record = {"target": context.get("target"), "mode": context.get("render_mode"),
                      "origin": context.get("origin", "background"), "dry_run": self.chaotic_dry_run,
                      "transport": meta.get("transport"), "badge": self.badge.get("state"),
                      "sent_at": time.time()}
            try:
                frames.capture(data, record)
            except Exception as error:  # noqa: BLE001 -- capture must never break a send
                LOG.warning("frame capture failed: %s", error)

        def _target_key(self, target) -> str:
            return repr(tuple(target)) if target else "None"

        def _decorate(self, data: Optional[bytes], mode=None, payload=None) -> Optional[bytes]:
            """Brand mark + agent badge.  Runs at render and again at send: idempotent.

            The stock AI Agent module draws its clock at (476, 22), inside the status slot, and
            already shows the agent state in full, so that frame gets no status-row pill."""
            if data is None:
                return data
            agent = self.cfg.get("agent", {})
            brand = bool(self.cfg.get("branding", {}).get("mark", True)) and not NO_BRAND.get()
            state = self.badge.get("state") if agent.get("badge", True) else None
            position = agent.get("badge_position", "status")
            in_status_row = position == "status" or position not in frames.BADGE_POSITIONS
            if state and in_status_row and _is_agent_module_frame(mode, payload):
                state = None
            return frames.decorate(data, brand=brand, state=state, provider=self.badge.get("provider", ""),
                                   position=position)

        def _render_bytes(self, mode: str, payload: dict):
            """In-process render only; never spawns upstream's render_subprocess.py."""
            if isinstance(payload, dict) and payload.get(CHAOTIC_BASE) is not None:
                return self._redraw_battery_on_base(payload)
            if isinstance(mode, str) and mode.startswith("screen:"):
                return None if mode == "screen:splash" else self._redraw_chaotic_screen(mode, payload)
            payload = main.render_context(mode, payload, self.settings)
            if not self._ensure_rendering_ready():
                return None
            try:
                return self._decorate(main._render_bytes_locally(mode, payload), mode, payload)
            except Exception as exc:  # noqa: BLE001 -- upstream reports render failures this way
                self._last_error = f"Local render failed: {exc}"
                LOG.error(self._last_error)
                return None

        async def _send_prepared_bytes(self, data_bytes: bytes, *, foreground_request=None,
                                       render_mode=None, render_payload=None) -> bool:
            data_bytes = self._decorate(data_bytes, render_mode, render_payload)
            preview = PREVIEW.get()
            if preview is not None:
                preview["bytes"] = data_bytes
                return True
            target = self._get_active_display_target()
            plan = self.refresh_policy.plan(target) if target else None
            scheduled = asyncio.current_task() is self._background_refresh_task
            if (scheduled and plan is not None and plan.fast and plan.skip_identical
                    and data_bytes == self._chaotic_last_input):
                self._chaotic_last_finished_mono = time.monotonic()
                self._chaotic_fast_identical += 1
                return True
            if self.standby:
                self._capture_suppressed(data_bytes, target, render_mode)
                return False
            token = SENDING.set({"target": list(target) if target else None, "render_mode": render_mode,
                                 "origin": "foreground" if foreground_request is not None else "background"})
            try:
                ok = await super()._send_prepared_bytes(data_bytes, foreground_request=foreground_request,
                                                        render_mode=render_mode, render_payload=render_payload)
            finally:
                SENDING.reset(token)
            self._chaotic_last_finished_mono = time.monotonic()
            if ok:
                self._chaotic_fast_identical = 0
                self._chaotic_last_input = data_bytes
                self._chaotic_badge_on_panel = dict(self.badge)
                self._chaotic_last_sent[self._target_key(target)] = main.display_now(main.with_context({}, self.settings))
                if isinstance(self._last_transfer, dict):
                    self._last_transfer["dry_run"] = self.chaotic_dry_run
            return ok

        def _capture_suppressed(self, data_bytes: bytes, target, render_mode) -> bool:
            """Record the frame standby kept off the panel; rewrites the files only when the
            bytes (or the standby reason) changed or the PNG went missing."""
            png = paths.state_dir() / "suppressed_frame.png"
            key = (hashlib.sha256(data_bytes or b"").hexdigest(), self.standby_reason)
            if key == self._chaotic_suppressed_key and png.exists():
                return False
            frames.capture(data_bytes, {"target": list(target) if target else None, "mode": render_mode,
                                        "suppressed": True, "reason": self.standby_reason,
                                        "dry_run": False, "sent_at": time.time()},
                           png=png, meta_path=paths.state_dir() / "suppressed_frame.json")
            self._chaotic_suppressed_key = key
            return True

        # -- BLE touchpoints that are subprocesses (bluetoothctl) -------------------
        def _read_bluetoothctl_info(self, address: str) -> dict:
            """Battery/advert read from BlueZ's cache.  ``bluetoothctl info`` exits 1 when
            BlueZ has dropped a disconnected device from its cache, which is normal between
            transfers; that case is logged at DEBUG instead of upstream's WARNING (25 per
            44 min before the persistent link).  Real errors still warn."""
            if self._radio_simulated_or_blocked():
                return {}
            import subprocess
            try:
                probe = subprocess.run(["bluetoothctl", "info", address], capture_output=True, text=True, timeout=8)
            except Exception:  # noqa: BLE001 -- fall back to upstream (it logs the real error)
                return super()._read_bluetoothctl_info(address)
            if probe.returncode == 1 and "not available" in (probe.stdout + probe.stderr).lower():
                LOG.debug("bluetoothctl info: %s not in BlueZ cache (panel idle/disconnected)", address)
                return {}
            return super()._read_bluetoothctl_info(address)

        def _run_bluetoothctl(self, *args: str, timeout: int = 20):
            if self._radio_simulated_or_blocked():
                return False, "Bluetooth is simulated or suppressed by Chaotic E-Ink"
            return super()._run_bluetoothctl(*args, timeout=timeout)

        def _scan_bluetoothctl_devices(self) -> list:
            return [] if self._radio_simulated_or_blocked() else super()._scan_bluetoothctl_devices()

        def _try_system_connect(self, address: str) -> bool:
            return False if self._radio_simulated_or_blocked() else super()._try_system_connect(address)

        async def _recover_bluez_discovery(self) -> None:
            if not self._radio_simulated_or_blocked():
                await super()._recover_bluez_discovery()

        def _refresh_display_battery_from_bluez_cache(self) -> None:
            if not self._radio_simulated_or_blocked():
                super()._refresh_display_battery_from_bluez_cache()

        # -- targets: the "chaotic" kind -------------------------------------------
        def chaotic_screen_active(self) -> Optional[str]:
            screen = self.cfg.get("active_screen")
            if screen and self.settings.get("mode") == "custom":
                return screen
            return None

        def _get_active_display_target(self):
            screen = self.chaotic_screen_active()
            if screen:
                return ("chaotic", screen)
            return super()._get_active_display_target()

        def _chaotic_cadence(self, target) -> Optional[int]:
            if target and target[0] == "chaotic":
                screen_id = str(target[1])
                try:
                    module = screens.get(screen_id)
                    refresh_for = getattr(module, "refresh_for", None)
                    if callable(refresh_for):     # per-option interval (photo album)
                        options = screens.validate_options(
                            module, (self.cfg.get("screen_options") or {}).get(screen_id))
                        return int(refresh_for(options))
                except (screens.ScreenError, ValueError, TypeError):
                    pass
                return screens.refresh_seconds(screen_id)
            return None

        def _is_scheduled_refresh_target(self, target) -> bool:  # upstream: staticmethod
            return self.refresh_policy.plan(target) is not None

        def _should_run_photo_frame_loop(self) -> bool:
            return False if self.chaotic_screen_active() else super()._should_run_photo_frame_loop()

        async def _render_chaotic_screen(self, screen_id: str) -> Optional[bytes]:
            return (await self._render_chaotic_frame(screen_id))[0]

        async def _render_chaotic_frame(self, screen_id: str):
            """(frame bytes, render_payload) for a Chaotic screen; the payload lets the
            post-query battery redraw repaint only the battery (see ``_chaotic_frame``)."""
            module = screens.get(screen_id)
            options = screens.validate_options(module, (self.cfg.get("screen_options") or {}).get(screen_id))
            main._ensure_pillow()
            ctx = screens.Context(main=main, core=self, options=options,
                                  now=main.display_now(main.with_context({}, self.settings)))
            image = await asyncio.to_thread(module.render, ctx)
            return self._chaotic_frame(image)

        def _chaotic_frame(self, image):
            """Battery + decoration for a rendered Chaotic image.  Returns the frame bytes and a
            render_payload holding the image without the battery, so that upstream's redraw after
            the frame's device-info reply draws the fresh value on that same image instead of
            rendering the screen a second time (no second live sample or photo pass)."""
            if image.mode != "RGB":
                image = image.convert("RGB")
            base = image.copy()
            data = self._decorate(main._prepare(self._with_battery(image)))
            return data, {"data": {}, CHAOTIC_BASE: base}

        def _redraw_battery_on_base(self, payload):
            snap = (payload.get("data") or {}).get("_display_battery_snapshot") or {}
            try:
                image = self._with_battery(payload[CHAOTIC_BASE].copy(), percent=snap.get("batteryPercent"))
                return self._decorate(main._prepare(image))
            except Exception as error:  # noqa: BLE001 -- upstream then keeps the frame it has
                LOG.warning("battery redraw skipped: %s", error)
                return None

        def _redraw_chaotic_screen(self, mode, payload):
            """Upstream calls ``_render_bytes`` after the frame's device-info reply to redraw the
            battery with the fresh value; for Chaotic screens re-render here (on failure upstream
            keeps the frame it already has)."""
            snap = ((payload or {}).get("data") or {}).get("_display_battery_snapshot") or {}
            try:
                module = screens.get(mode.split(":", 1)[1])
                options = screens.validate_options(module, (self.cfg.get("screen_options") or {}).get(
                    mode.split(":", 1)[1]))
                ctx = screens.Context(main=main, core=self, options=options,
                                      now=main.display_now(main.with_context({}, self.settings)))
                image = self._with_battery(module.render(ctx), percent=snap.get("batteryPercent"))
                return self._decorate(main._prepare(image))
            except Exception as error:  # noqa: BLE001
                LOG.warning("battery redraw of %s skipped: %s", mode, error)
                return None

        _UNSET = object()

        def _with_battery(self, image, percent=_UNSET):
            """Every Chaotic screen carries the panel battery icon, drawn by upstream's own
            ``_draw_display_battery`` (same box, style and level as the stock modules)."""
            try:
                if image.mode != "RGB":
                    image = image.convert("RGB")
                from . import battery as _battery
                if percent is self._UNSET:
                    # Same as stock's pre-send state: the cached value only while the panel is
                    # connected, else '--' (``_display_battery_for_render`` would give a stale
                    # number or 0).  Sent frames get the fresh value after the device-info reply.
                    percent = None if _battery.unknown_now() else self._pending_display_battery_state()[0]
                snapshot = {"batteryPercent": percent,
                            "isCharging": self._display_charging_for_render(),
                            "updatedAt": time.time()}
                main._draw_display_battery(image, main.ImageDraw.Draw(image), snapshot)
            except Exception as error:  # noqa: BLE001 -- a missing icon must never block a frame
                LOG.warning("battery icon skipped: %s", error)
            return image

        async def _send_chaotic_screen(self, screen_id: str, foreground_request=None) -> bool:
            if not self._display_target_enabled():
                return False
            try:
                data, payload = await self._render_chaotic_frame(screen_id)
            except screens.ScreenError as error:
                self._last_error = str(error)
                await self._emit_status()
                return False
            return await self._send_prepared_bytes(data, foreground_request=foreground_request,
                                                   render_mode=f"screen:{screen_id}",
                                                   render_payload=payload)   # lets upstream redraw the battery

        async def _refresh_active_display(self, target) -> bool:
            if target and target[0] == "chaotic":
                return await self._send_chaotic_screen(str(target[1]))
            return await super()._refresh_active_display(target)

        async def rerender_current(self) -> bool:
            """Re-send what is on the panel now without advancing slideshows/timelines."""
            target = self._get_active_display_target()
            if target is None:
                return False
            kind = target[0]
            token = INTERNAL.set(True)
            try:
                if kind == "timeline":
                    return await self._refresh_timeline_mode(advance_after_send=False)
                if kind == "custom":
                    selected = (self.settings.get("custom_selected_path", "") or "").strip()
                    if not selected:
                        return False
                    return await self._send_custom_file_internal(selected, Path(selected).name, set_active=False)
                return await self._refresh_active_display(target)
            finally:
                INTERNAL.reset(token)

        # -- scheduler (refresh policy) ---------------------------------------------
        async def _scheduled_refresh_tick(self, now: datetime) -> bool:
            self._last_scheduler_observed_at = now
            if not self._should_run_refresh_loop():
                return False
            target = self._get_active_display_target()
            plan = self.refresh_policy.plan(target) if target else None
            if plan is None:
                return False
            # Standby: nothing reaches the panel, and the send path returns before it records
            # a finished/sent frame, so every tick would look due again.  Park the scheduler
            # and only re-render (suppressed) once per STANDBY_RECHECK_SEC.
            if not self.standby:
                self._chaotic_standby_render_mono = None
            elif (self._chaotic_standby_render_mono is not None
                  and time.monotonic() - self._chaotic_standby_render_mono < STANDBY_RECHECK_SEC):
                return False
            if self._ble_lock is not None and self._ble_lock.locked():
                return False
            if self._latest_background_refresh_request is not None or (
                    self._background_refresh_task is not None and not self._background_refresh_task.done()):
                return False
            if plan.fast:
                target_key = self._target_key(target)
                if target_key != self._chaotic_fast_target:
                    self._chaotic_fast_target = target_key
                    self._chaotic_fast_identical = 0
                backoff = (0.0 if fast_minute_turned(now, self._chaotic_fast_render_minute)
                           else fast_idle_backoff(self._chaotic_fast_identical))
                if not fast_due(plan, time.monotonic(), self._chaotic_last_finished_mono, backoff):
                    return False
                self._chaotic_fast_render_minute = bucket(now, LIVE_SEC)
                self._chaotic_fast_counter += 1
                self._chaotic_fast_renders += 1
                key = ("fast", target_key, self._chaotic_fast_counter)
            else:
                if not scheduled_due(plan, now, self._chaotic_last_sent.get(self._target_key(target))):
                    return False
                key = ("bucket", self._target_key(target), bucket(now, plan.cadence))
                if key == self._scheduled_refresh_inflight_key:
                    return False
            if self.standby:
                self._chaotic_standby_render_mono = time.monotonic()
                self._chaotic_standby_renders += 1
            # fast mode and standby re-checks can fire often: keep the journal quiet (DEBUG)
            (LOG.debug if plan.fast or self.standby else LOG.info)(
                "scheduled refresh due target=%s cadence=%s fast=%s standby=%s",
                target, plan.cadence, plan.fast, self.standby)
            self._queue_scheduled_refresh(key, target)
            return True

        # -- keep-alive and explicit auto-refresh choice ----------------------------
        def apply_keep_alive(self) -> bool:
            if not self.cfg.get("keep_auto_refresh", True) or not self._connection_enabled():
                return False
            target = self._get_active_display_target()
            if target is None or self.refresh_policy.plan(target) is None or self.settings.get("auto_refresh"):
                return False
            self.settings["auto_refresh"] = True
            main._save_settings(self.settings, changed_keys={"auto_refresh"})
            self._sync_refresh_loop(restart=True)
            LOG.info("keep-alive: auto refresh turned on for %s", target)
            return True

        async def set_auto_refresh(self, enabled: bool) -> bool:
            self._update_cfg({"keep_auto_refresh": bool(enabled)})
            return await super().set_auto_refresh(enabled)

        def _set_active_module(self, module_id) -> None:
            """Upstream re-enables auto refresh whenever a module is selected; an explicit
            user turn-off (``keep_auto_refresh`` false) must survive target changes."""
            before = bool(self.settings.get("auto_refresh"))
            super()._set_active_module(module_id)
            if not before and self.settings.get("auto_refresh") and not self.cfg.get("keep_auto_refresh", True):
                self.settings["auto_refresh"] = False
                main._save_settings(self.settings, changed_keys={"auto_refresh"})
                self._sync_refresh_loop(restart=True)

        async def save_settings(self, new_settings: dict) -> bool:
            if isinstance(new_settings, dict):
                if "auto_refresh" in new_settings:
                    self._update_cfg({"keep_auto_refresh": bool(new_settings["auto_refresh"])})
                if "mode" in new_settings and not INTERNAL.get():
                    self._clear_chaotic_state()
            return await super().save_settings(new_settings)

        def _clear_chaotic_state(self) -> None:
            if self.cfg.get("active_screen") or self.cfg.get("previous_target"):
                self._update_cfg({"active_screen": None, "previous_target": None}, allow_internal=True)

        # -- agent: badge only by default (design rule) ----------------------
        async def set_agent_status(self, event):
            if self.cfg.get("agent", {}).get("takeover", "off") == "auto":
                return await super().set_agent_status(event)
            return await self.store_agent_status(event)

        async def store_agent_status(self, event) -> dict:
            snapshot = main.normalize_agent_event(event, now=time.time())
            if not isinstance(event, dict) or not any(k in event for k in ("language", "lang", "locale")):
                snapshot["language"] = main._system_agent_language()
            self._agent_status = snapshot
            await main.decky.emit("agent_status_update", snapshot)
            return snapshot

        async def clear_agent_status(self) -> bool:
            if self.bridge is not None:
                self.bridge.reset()
            await self.set_agent_status({"state": "idle"})
            self.set_badge(None)
            return True

        def agent_screen_selected(self) -> bool:
            target = self._get_active_display_target()
            return bool(target and target[0] in ("module", "timeline") and target[1] == main.AGENT_MODULE_ID)

        def set_badge(self, state: Optional[str], provider: str = "") -> None:
            new = {"state": state, "provider": provider if state else ""}
            if new == self.badge:
                return
            self.badge = new
            if self.cfg.get("agent", {}).get("badge", True):
                self.request_frame_update("badge")

        def request_frame_update(self, reason: str) -> None:
            """Coalesced re-render for badge/agent-screen changes (never more often than
            ``agent.min_push_interval_sec``; skipped when the schedule refreshes soon)."""
            self._chaotic_badge_dirty = True
            self._chaotic_fast_identical = 0  # fast mode: render again right away
            loop = getattr(self, "_chaotic_loop", None)
            if loop is None:
                return
            if self._chaotic_badge_task is None or self._chaotic_badge_task.done():
                self._chaotic_badge_task = loop.create_task(self._frame_update_worker())

        async def _frame_update_worker(self) -> None:
            gap = float(self.cfg.get("agent", {}).get("min_push_interval_sec", 20))
            while self._chaotic_badge_dirty:
                wait = self._chaotic_last_badge_push + gap - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                if self._ble_lock is not None and self._ble_lock.locked():
                    await asyncio.sleep(1.0)
                    continue
                self._chaotic_badge_dirty = False
                if not self._display_target_enabled() or self.standby:
                    return
                if self.badge == self._chaotic_badge_on_panel:
                    continue  # flipped back to what the panel already shows: no redraw, no flash
                target = self._get_active_display_target()
                plan = self.refresh_policy.plan(target) if target else None
                if plan is not None and plan.fast:
                    return  # the fast scheduler picks the new frame up by itself
                if plan is not None and plan.cadence and plan.cadence - offset_in_bucket(
                        main.display_now(main.with_context({}, self.settings)), plan.cadence) <= gap:
                    continue  # the next scheduled frame carries the change
                self._chaotic_last_badge_push = time.monotonic()
                try:
                    ok = await self.rerender_current()
                except Exception as error:  # noqa: BLE001
                    LOG.warning("badge refresh failed: %s", error)
                    ok = False
                if not ok and self._ble_lock is not None and self._ble_lock.locked():
                    self._chaotic_badge_dirty = True

        async def _refresh_codex_status(self, force: bool = False) -> dict:
            if not self.cfg.get("codex_telemetry", True):
                return {}
            return await super()._refresh_codex_status(force)

        def _capture_agent_restore_target(self) -> dict:
            target = super()._capture_agent_restore_target()
            target["chaotic_screen"] = self.chaotic_screen_active()
            return target

        async def _restore_agent_target(self) -> bool:
            target = self._agent_restore_target
            if isinstance(target, dict) and target.get("chaotic_screen"):
                self._update_cfg({"active_screen": target["chaotic_screen"]}, allow_internal=True)
            return await super()._restore_agent_target()

        # -- background loops ------------------------------------------------------
        async def _watchdog_loop(self) -> None:
            last_tick = time.time()
            last_check = 0.0
            while True:
                await asyncio.sleep(WATCHDOG_TICK)
                now = time.time()
                resumed = now - last_tick > RESUME_JUMP + WATCHDOG_TICK
                last_tick = now
                if not self.cfg.get("watchdog", True) or self.standby:
                    continue
                if resumed or now - last_check >= WATCHDOG_PERIOD:
                    last_check = now
                    self.watchdog_check(resumed=resumed)
                self.refresh_loop_check()
                await self.stale_frame_check()

        def refresh_loop_check(self) -> bool:
            """Restart upstream's refresh loop when it should run but is not running.

            A BLE drop makes ``_sync_refresh_loop`` stop the loop (``_device_connected`` is
            False for a moment); when a send path then reconnects on its own, nothing restarts
            it and the per-minute refresh silently stops.  Seen live 2026-11-15 01:07: for five
            hours only agent-badge sends and the 15-min stale-frame guard reached the panel."""
            if not self._should_run_refresh_loop():
                return False
            task = getattr(self, "_refresh_task", None)
            if task is not None and not task.done():
                return False
            LOG.warning("watchdog: scheduled refresh loop was not running; restarting it")
            self._chaotic_loop_restarts = getattr(self, "_chaotic_loop_restarts", 0) + 1
            self._sync_refresh_loop()
            return True

        def watchdog_check(self, *, resumed: bool = False) -> bool:
            busy = any(t is not None and not t.done() for t in (self._reconnect_task, self._startup_connect_task))
            if (self._connection_enabled() and self.settings.get("device_address")
                    and not self._device_connected and not busy):
                LOG.info("watchdog: reconnecting (%s)", "resume" if resumed else "periodic")
                self._ensure_reconnect_task()
                return True
            return False

        async def stale_frame_check(self) -> bool:
            target = self._get_active_display_target()
            plan = self.refresh_policy.plan(target) if target else None
            if plan is None or plan.fast or not self._device_connected:
                return False
            completed = (self._last_transfer or {}).get("completed_at")
            limit = max(3 * plan.cadence, 900)
            now = time.time()
            if completed is None or now - completed < limit or now - self._chaotic_stale_refresh_at < limit:
                return False
            self._chaotic_stale_refresh_at = now
            LOG.warning("stale-frame guard: last frame %.0fs ago; refreshing", now - completed)
            return await self.refresh_now()

        async def _interlock_loop(self) -> None:
            silent = 0
            while True:
                answering = await stock_daemon_answering()
                if answering and self.chaotic_owner:
                    silent = 0
                    if not self.standby:
                        self.enter_standby("the stock JSAUX daemon answers on port 39062")
                        health.raise_attention("two_daemons", "Stock JSAUX daemon is running while Chaotic owns "
                                               "the panel; Chaotic is in standby", health.ERROR)
                elif self.transport.pool.client is not None and self._desktop_owner_active():
                    await self.transport.pool.close_now()   # the desktop app needs the radio
                elif self.standby and self.chaotic_owner and paths.owner_flag().exists():
                    silent += 1
                    if silent >= 2:
                        self.leave_standby()
                        health.clear_attention("two_daemons")
                await asyncio.sleep(INTERLOCK_PERIOD)

        async def _attention_loop(self) -> None:
            while True:
                await asyncio.sleep(30)
                with contextlib.suppress(Exception):
                    await self.maybe_show_attention()

        async def maybe_show_attention(self) -> Optional[str]:
            if not self.cfg.get("attention_frames", True) or self.standby or not self._device_connected:
                return None
            today = time.strftime("%Y-%m-%d")
            shown = dict(self.cfg.get("attention_shown") or {})
            for item in health.read().get("attention", []):
                code = item.get("code")
                if item.get("severity") == health.INFO or shown.get(code) == today:
                    continue
                shown[code] = today
                self._update_cfg({"attention_shown": shown}, allow_internal=True)
                await self.show_transient_screen("attention", {"reason": item.get("message", ""), "code": code},
                                                 ATTENTION_FRAME_SEC)
                return code
            return None

        async def show_transient_screen(self, screen_id: str, options: dict, seconds: float) -> bool:
            ok = await self.chaotic_show_screen(screen_id, options)

            async def restore():
                await asyncio.sleep(seconds)
                if self.cfg.get("active_screen") == screen_id:
                    await self.chaotic_clear_screen()

            self._chaotic_attention_task = asyncio.get_running_loop().create_task(restore())
            return ok

        def _on_game_change(self, previous, current) -> None:
            loop = getattr(self, "_chaotic_loop", None)
            if loop is None:
                return
            asyncio.run_coroutine_threadsafe(self.apply_game_policy(previous, current), loop)

        async def apply_game_policy(self, previous, current) -> Optional[str]:
            policy = self.cfg.get("game_policy", {})
            if self.standby:
                return None
            if policy.get("mode") == "game_time" and current and not previous:
                self._chaotic_game_target = self._capture_agent_restore_target()
                await self._dispatch_internal("send_module", [1])
                return "game_time"
            if not current and previous and self._chaotic_game_target is not None:
                target, self._chaotic_game_target = self._chaotic_game_target, None
                if policy.get("restore", True):
                    await self._restore_target(target)
                    return "restored"
            if not current and previous:
                self.request_frame_update("game exited")  # in-game cadence ends: refresh soon
            return None

        async def _dispatch_internal(self, method: str, args: list):
            result = await getattr(self, method)(*args)
            if self.publish_control_state is not None:
                await self.publish_control_state()
            return result

        async def _restore_target(self, target: dict) -> bool:
            """Put back a captured target (game exit, clear_screen) through the stock restore step.

            The stock step restores from ``_agent_restore_target``; an agent takeover that is in
            progress keeps its own saved target, so that slot is lent and handed back."""
            self._update_cfg({"active_screen": target.get("chaotic_screen") or None,
                                          "previous_target": None}, allow_internal=True)
            lent = (self._agent_restore_target, self._agent_takeover_active)
            self._agent_restore_target = dict(target)
            token = INTERNAL.set(True)
            try:
                ok = await super()._restore_agent_target()
            finally:
                INTERNAL.reset(token)
                self._agent_restore_target, self._agent_takeover_active = lent
            if self.publish_control_state is not None:
                await self.publish_control_state()
            return bool(ok)

        # -- Chaotic RPC methods ---------------------------------------------------
        async def chaotic_info(self) -> dict:
            from . import fonts
            site = os.environ.get("CHAOTIC_EINK_RUNTIME_SITE", "")
            return {
                "chaotic_version": __version__, "upstream_version": main.FW_VERSION,
                "python": sys.version.split()[0], "abi": "cp%d%d" % sys.version_info[:2],
                "python_executable": sys.executable, "site_dir": site, "sys_path": list(sys.path),
                "owner": "chaotic" if paths.owner_flag().exists() else "stock",
                "dry_run": self.chaotic_dry_run, "standby": self.standby, "standby_reason": self.standby_reason,
                "transport": self.transport.describe(), "fps_source": game.fps_source(),
                "refresh": self.refresh_policy.describe(self._get_active_display_target()),
                "badge": dict(self.badge), "in_game": self.game_watch.current,
                "paths": {"config": str(paths.config_dir()), "state": str(paths.state_dir()),
                          "share": str(paths.share_dir()), "last_frame": str(paths.last_frame_png())},
                "fonts": fonts.status(), "uptime_sec": round(time.time() - self.chaotic_started_at, 1),
                "battery_raw": __import__("chaotic_eink.battery", fromlist=["summary"]).summary(last=6),
                "module_leaks": _module_leaks(site),
                "pid": os.getpid(),
            }

        async def chaotic_get_config(self) -> dict:
            # loading resolves the shared theme file: off the event loop
            return config_mod.public_view(self.reload_config(await asyncio.to_thread(config_mod.load)))

        async def chaotic_set_config(self, values: dict) -> dict:
            self.cfg = await asyncio.to_thread(config_mod.update, values)
            if "refresh" in values or "game_policy" in values:
                self.apply_keep_alive()
                if self.transport.mode == "real":
                    self._apply_keep_connected()
                self._sync_refresh_loop(restart=True)
            if "agent" in values:
                self.request_frame_update("agent config")
            return config_mod.public_view(self.cfg)

        async def chaotic_get_refresh(self) -> dict:
            return self.refresh_policy.describe(self._get_active_display_target())

        async def chaotic_set_refresh(self, mode: str = "", live_interval_sec: int = 0,
                                      in_game_interval_sec: int = 0, fast_min_gap_sec: int = -1) -> dict:
            values: dict[str, Any] = {}
            if mode:
                values["mode"] = mode
            if live_interval_sec:
                values["live_interval_sec"] = int(live_interval_sec)
            if in_game_interval_sec:
                values["in_game_interval_sec"] = int(in_game_interval_sec)
            if fast_min_gap_sec >= 0:
                values["fast_min_gap_sec"] = int(fast_min_gap_sec)
            await self.chaotic_set_config({"refresh": values})
            return await self.chaotic_get_refresh()

        async def chaotic_last_frame(self) -> dict:
            from .fsutil import read_json
            meta = read_json(paths.last_frame_meta(), None) or {}
            return {"path": str(paths.last_frame_png()) if paths.last_frame_png().exists() else None,
                    "sent_at": meta.get("sent_at"), "mode": meta.get("mode"), "target": meta.get("target"),
                    "sha256": meta.get("sha256"), "dry_run": meta.get("dry_run"),
                    "transport_confirmed": bool((self._last_transfer or {}).get("transport_confirmed")),
                    "badge": meta.get("badge")}

        async def chaotic_preview(self, target: str, options: dict | None = None, save_to: str = "") -> dict:
            from .preview import preview_bytes
            data = await preview_bytes(self, main, target, options or {})
            preview_dir = (paths.state_dir() / "preview").resolve()
            out = preview_dir / (hashlib.sha256(target.encode()).hexdigest()[:10] + ".png")
            if save_to:   # RPC callers may only name a file inside the preview folder (security)
                wanted = Path(save_to).expanduser()
                wanted = (preview_dir / wanted.name) if not wanted.is_absolute() else wanted.resolve()
                if wanted.parent != preview_dir:
                    raise ValueError(f"save_to must be inside {preview_dir}")
                out = wanted
            png = frames.png_bytes(data)
            from .fsutil import atomic_write_bytes
            atomic_write_bytes(out, png)
            return {"path": str(out), "width": frames.WIDTH, "height": frames.HEIGHT,
                    "sha256": hashlib.sha256(data).hexdigest(), "target": target}

        # -- photo albums (~/Pictures/Chaotic Albums) ---------------------------------------
        async def chaotic_album_list(self) -> list:
            from . import albums
            return await asyncio.to_thread(albums.list_albums)

        async def chaotic_album_get(self, album: str) -> dict:
            from . import albums
            data = await asyncio.to_thread(albums.load, album)
            for photo in data["photos"]:
                _album_view(photo)
            data["folder"] = albums.album_dir(album).name
            data["path"] = str(albums.album_dir(album))
            data["outdated"] = albums.outdated(data)
            return data

        async def chaotic_album_create(self, name: str) -> dict:
            from . import albums
            return await asyncio.to_thread(albums.create, name)

        async def chaotic_album_rename(self, album: str, new_name: str) -> dict:
            from . import albums
            return await asyncio.to_thread(albums.rename, album, new_name)

        async def chaotic_album_delete(self, album: str, confirm: bool = False) -> dict:
            from . import albums
            if not confirm:
                raise ValueError("deleting an album needs confirm=true (it is moved to the Trash)")
            return {"album": album, "result": await asyncio.to_thread(albums.remove_album, album)}

        async def chaotic_album_settings(self, album: str, values: dict) -> dict:
            from . import albums
            data = await asyncio.to_thread(lambda: albums.settings(album, **(values or {})))
            await self._album_rerender_if_showing(album)
            return data

        async def chaotic_album_add(self, album: str, paths: list, source: str = "local", auto: bool = True,
                                    create: bool = True, captions: dict | None = None) -> dict:
            from . import albums
            def work():
                try:
                    albums.load(album)
                except albums.AlbumError:
                    if not create:
                        raise
                    albums.create(album)
                return albums.add_photos(album, list(paths or []), source=source, auto=auto, captions=captions)
            return await asyncio.to_thread(work)

        async def chaotic_album_photo(self, album: str, photo: str, adjust: dict | None = None,
                                      replace: bool = False, hidden: bool | None = None,
                                      caption: str | None = None, reviewed: str | None = None,
                                      clear: list | None = None) -> dict:
            from . import albums
            result = await asyncio.to_thread(lambda: albums.update_photo(
                album, photo, adjust=adjust, replace=replace, hidden=hidden, caption=caption, reviewed=reviewed,
                clear=clear))
            await self._album_rerender_if_showing(album)
            return _album_view(result)

        async def chaotic_album_retune(self, album: str, photo: str, keep_manual: bool = False) -> dict:
            from . import albums
            result = await asyncio.to_thread(lambda: albums.retune(album, photo, keep_manual=keep_manual))
            return _album_view(result)

        async def chaotic_album_retune_all(self, album: str, keep_manual: bool = True,
                                           only_outdated: bool = False) -> dict:
            """Reprocess every photo from its untouched original (manual values kept by default)."""
            from . import albums
            result = await asyncio.to_thread(lambda: albums.retune_all(album, keep_manual=keep_manual,
                                                                        only_outdated=only_outdated))
            await self._album_rerender_if_showing(album)
            return result

        async def chaotic_album_remove_photo(self, album: str, photo: str, delete_file: bool = False) -> dict:
            from . import albums
            return await asyncio.to_thread(lambda: albums.remove_photo(album, photo, delete_file=delete_file))

        async def chaotic_album_reorder(self, album: str, ids: list) -> dict:
            from . import albums
            await asyncio.to_thread(albums.reorder, album, list(ids or []))
            return {"ok": True}

        async def chaotic_album_preview(self, album: str, photo: str, adjust: dict | None = None) -> dict:
            """Render the exact E-Ink frame for a photo (optionally with trial adjustments) to a PNG
            under state/preview; nothing is sent to the panel."""
            from . import albums
            def work():
                data = albums.load(album)
                p = albums.find(data, photo)
                frame = albums.render_eink(album, p, caption=albums.caption_for(data, p), adjust=adjust or {},
                                           fonts=main.F)
                out = paths.state_dir() / "preview" / f"album-{p['id']}.png"
                out.parent.mkdir(parents=True, exist_ok=True)
                frame.convert("1").save(out)
                trial = {**p, "adjust": {**(p.get("adjust") or {}), **(adjust or {})}}
                return {"path": str(out), "photo": p["id"], "effective": albums.effective(trial),
                        "frame": albums.frame_for(trial, albums.effective(trial), albums.EINK_W,
                                                  albums.EINK_H - albums.STATUS_H)}
            return await asyncio.to_thread(work)

        async def chaotic_album_show(self, album: str) -> bool:
            from . import albums
            await asyncio.to_thread(albums.load, album)            # clear error for unknown albums
            return await self.chaotic_show_screen("album", {"album": albums.album_dir(album).name})

        async def chaotic_album_show_pixel(self, album: str) -> dict:
            """Start the same album on the Chaotic Pixel (colour, crossfades), if it is installed."""
            from . import albums
            folder = await asyncio.to_thread(lambda: (albums.load(album), albums.album_dir(album).name)[1])
            body = json.dumps({"id": "album", "params": {"album": folder}}).encode()

            def post():
                import urllib.error
                import urllib.request
                request = urllib.request.Request(PIXEL_OP_URL + "set_screen", data=body, method="POST",
                                                 headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(request, timeout=10) as reply:
                        return json.loads(reply.read() or b"{}")
                except urllib.error.HTTPError as error:
                    return json.loads(error.read() or b"{}")
                except OSError as error:
                    raise RuntimeError(f"Chaotic Pixel is not running ({error})") from error
            reply = await asyncio.to_thread(post)
            if not reply.get("ok", True) or reply.get("error"):
                raise RuntimeError(f"Chaotic Pixel refused: {reply.get('message') or reply.get('error')}")
            return {"album": folder, "pixel": reply.get("result", reply)}

        async def _album_rerender_if_showing(self, album: str) -> None:
            if self.cfg.get("active_screen") == "album":
                opts = (self.cfg.get("screen_options") or {}).get("album") or {}
                from . import albums
                if opts.get("album") in ("", None, albums.album_dir(album).name):
                    self._sync_refresh_loop(restart=True)

        async def chaotic_list_screens(self) -> list:
            return screens.listing()

        async def chaotic_show_screen(self, screen_id: str, options: dict | None = None) -> bool:
            module = screens.get(screen_id)
            validated = screens.validate_options(module, options)
            if not self.chaotic_screen_active() and not self.cfg.get("previous_target"):
                previous = self._capture_agent_restore_target()
            else:
                previous = self.cfg.get("previous_target")
            screen_options = dict(self.cfg.get("screen_options") or {})
            screen_options[screen_id] = validated
            self._update_cfg({"active_screen": screen_id, "screen_options": screen_options,
                                          "previous_target": previous}, allow_internal=True)
            self.settings["mode"] = "custom"
            self.settings["display_mode"] = "single"
            self.settings["auto_refresh"] = getattr(module, "REFRESH_SECONDS", None) is not None or self.settings.get("auto_refresh", False)
            main._save_settings(self.settings, changed_keys={"mode", "display_mode", "auto_refresh"})
            self._sync_refresh_loop(restart=True)
            return await self._run_foreground_display_request(
                lambda request: self._send_chaotic_screen(screen_id, foreground_request=request))

        async def chaotic_clear_screen(self) -> bool:
            previous = self.cfg.get("previous_target")
            if not self.cfg.get("active_screen"):
                return False
            if not isinstance(previous, dict):
                previous = {"mode": "dashboard", "display_mode": "single", "auto_refresh": True}
            return await self._restore_target({**previous, "chaotic_screen": None})

        async def chaotic_push_text(self, title: str, body: str, hold: bool = True) -> bool:
            if hold:
                return await self.chaotic_show_screen("note", {"title": str(title), "body": str(body)})
            module = screens.get("note")
            ctx = screens.Context(main=main, core=self, options=screens.validate_options(module, {"title": title, "body": body}),
                                  now=datetime.now())
            main._ensure_pillow()
            data, payload = self._chaotic_frame(module.render(ctx))
            return await self._run_foreground_display_request(
                lambda request: self._send_prepared_bytes(data, foreground_request=request, render_mode="text",
                                                          render_payload=payload))

        def _load_push_image(self, path: str, image_base64: str):
            main._ensure_pillow()
            if image_base64:
                raw = base64.b64decode(image_base64, validate=False)
                if len(raw) > BASE64_LIMIT:
                    raise ValueError("image_base64 is limited to 1 MB")
                source = main.Image.open(io.BytesIO(raw))
            elif path:
                source = main.Image.open(Path(path).expanduser())
            else:
                raise ValueError("give path or image_base64")
            source.load()
            return source

        def prepare_push_image(self, path: str = "", image_base64: str = "", fit: str = "contain", dither: bool = True):
            from .screens.image import fit_image
            fitted = fit_image(main, self._load_push_image(path, image_base64), fit)
            mode = main.Image.Dither.FLOYDSTEINBERG if dither else main.Image.Dither.NONE
            return fitted.convert("L").convert("1", dither=mode)

        async def chaotic_push_image(self, path: str = "", image_base64: str = "", fit: str = "contain",
                                     dither: bool = True, hold: bool = True) -> dict:
            image = await asyncio.to_thread(self.prepare_push_image, path, image_base64, fit, dither)
            data = image.tobytes()
            digest = hashlib.sha256(data).hexdigest()
            if not hold:
                ok = await self._run_foreground_display_request(
                    lambda request: self._send_prepared_bytes(self._decorate(data), foreground_request=request,
                                                              render_mode="push"))
                return {"ok": ok, "held": False, "sha256": digest}
            assets = self._custom_asset_dir()
            assets.mkdir(parents=True, exist_ok=True)
            asset = assets / f"chaotic-push-{digest[:8]}.png"
            if not asset.exists():
                image.convert("RGB").save(asset, format="PNG")
            pushes = sorted(assets.glob("chaotic-push-*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
            for stale in pushes[CUSTOM_PUSH_KEEP:]:
                with contextlib.suppress(OSError):
                    stale.unlink()
            self.settings["custom_slideshow_enabled"] = False
            main._save_settings(self.settings, changed_keys={"custom_slideshow_enabled"})
            ok = await self.send_custom_file(str(asset), asset.name)
            return {"ok": ok, "held": True, "path": str(asset), "sha256": digest}

        async def chaotic_get_rotation(self) -> dict:
            return {"enabled": bool(self.settings.get("module_switch_enabled")),
                    "minutes": int(self.settings.get("module_switch_interval_minutes", 5) or 5),
                    "items": [f"module:{m}" for m in (self.settings.get("module_cycle_ids") or main.MODULE_SWITCH_MODULE_IDS)],
                    "stock_order": [f"module:{m}" for m in main.MODULE_SWITCH_MODULE_IDS]}

        async def chaotic_set_rotation(self, enabled: bool, minutes: int = 5, items: list | None = None) -> dict:
            values: dict[str, Any] = {"module_switch_enabled": bool(enabled),
                                      "module_switch_interval_minutes": int(minutes)}
            if items is not None:
                ids = []
                for item in items:
                    text = str(item)
                    if text.startswith("screen:"):
                        raise ValueError("Chaotic screens in the rotation are a later feature; use module:N")
                    if not text.startswith("module:"):
                        raise ValueError(f"rotation item {text!r} must look like module:N")
                    ids.append(int(text.split(":", 1)[1]))
                values["module_cycle_ids"] = ids
            token = INTERNAL.set(True)
            try:
                await super().save_settings(values)
            finally:
                INTERNAL.reset(token)
            return await self.chaotic_get_rotation()

        async def chaotic_agent_event(self, event: dict) -> dict:
            if self.bridge is None:
                raise RuntimeError("agent bridge not running")
            return await self.bridge.handle(event)

        async def chaotic_agent_state(self) -> dict:
            return self.bridge.state() if self.bridge is not None else {}

        async def chaotic_doctor(self, fix: bool = False) -> dict:
            from .doctor import daemon_checks
            return await daemon_checks(self, fix=fix)

        async def chaotic_job_start(self, method: str, args: list | None = None, kwargs: dict | None = None) -> dict:
            return self.jobs.start(method, args or [], kwargs or {})

        async def chaotic_job_status(self, job_id: str, wait_sec: float = 0) -> dict:
            return await self.jobs.status(job_id, wait_sec)

        async def chaotic_events(self, since_seq: int = 0, wait_sec: float = 0, limit: int = 200) -> dict:
            return await self.events.wait(int(since_seq), float(wait_sec), int(limit))

    # Stock target setters take over cleanly from a Chaotic screen.
    for name in STOCK_TARGET_SETTERS:
        original = getattr(Base, name)

        def make(original=original):
            async def wrapper(self, *args, **kwargs):
                if not INTERNAL.get():
                    self._clear_chaotic_state()
                ok = await original(self, *args, **kwargs)
                if ok and not INTERNAL.get():
                    self.apply_keep_alive()
                return ok
            wrapper.__name__ = original.__name__
            wrapper.__doc__ = original.__doc__
            return wrapper

        setattr(ChaoticCore, name, make())
    return ChaoticCore


def _module_leaks(site: str) -> list:
    """Modules loaded from outside the runtime site, the app dir and the stdlib."""
    if not site:
        return []
    from .probe import leaked_modules
    return leaked_modules(Path(site), paths.app_dir())


async def stock_daemon_answering(port: int = paths.STOCK_PORT, timeout: float = 2.0) -> bool:
    """Does something answer HTTP ``GET /v1/health`` on the stock port (read-only)?"""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(paths.HOST, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        writer.write(f"GET /v1/health HTTP/1.0\r\nHost: {paths.HOST}\r\n\r\n".encode())
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout)
        return line.startswith(b"HTTP/") and b" 200 " in line
    except (OSError, asyncio.TimeoutError):
        return False
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
