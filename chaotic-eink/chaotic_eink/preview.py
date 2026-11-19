# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Side-effect-free previews.

Instead of re-implementing upstream's compose blocks (which would drift), a preview runs
the *real* internal render path with the ``PREVIEW`` context variable set: the core's
``_send_prepared_bytes`` then captures the bytes and returns without touching the radio,
``main._save_settings`` is a no-op and ``decky.emit`` is muted for this task only
(context variables are per task, so a concurrent scheduled transfer is unaffected).
Every piece of in-memory display state the render path touches is snapshotted and
restored.  Foreground-request bookkeeping is never entered, so a preview can never
pre-empt a transfer in flight.
"""
from __future__ import annotations

import copy
from pathlib import Path

from . import screens
from .core import INTERNAL, PREVIEW

_STATE_ATTRS = ("_module_data", "_active_module_id", "_timeline_idx", "_last_error", "_agent_status",
                "_weather_cache", "_location_cache", "_location_refreshed_at", "_cycle_pos")
TARGETS = ("dashboard", "clock", "weather", "deck_status", "module:0..7", "custom:<path>", "text",
           "screen:<id>")


class PreviewError(ValueError):
    pass


def _snapshot(core) -> dict:
    state = {name: copy.deepcopy(getattr(core, name, None)) for name in _STATE_ATTRS}
    state.update({name: copy.deepcopy(value) for name, value in vars(core).items()
                  if name.startswith("_last_") and name.endswith("_signature")})
    state["settings"] = copy.deepcopy(core.settings)
    return state


def _restore(core, state: dict) -> None:
    for name, value in state.items():
        setattr(core, name, value)


async def preview_bytes(core, main, target: str, options: dict) -> bytes:
    target = str(target or "").strip()
    slot: dict = {}
    snapshot = _snapshot(core)
    preview_token = PREVIEW.set(slot)
    internal_token = INTERNAL.set(True)
    try:
        await _render(core, main, target, options or {})
    finally:
        INTERNAL.reset(internal_token)
        PREVIEW.reset(preview_token)
        _restore(core, snapshot)
    data = slot.get("bytes")
    if data is None:
        raise PreviewError(core._last_error or f"preview of {target!r} produced no frame")
    return data


async def _render(core, main, target: str, options: dict) -> None:
    if target == "dashboard":
        await core._send_dashboard_internal()
    elif target.startswith("module:"):
        module_id = int(target.split(":", 1)[1])
        if not 0 <= module_id <= 7:
            raise PreviewError("module id must be 0..7")
        if module_id == 6 and options.get("path"):
            await core._send_custom_file_internal(str(options["path"]), set_active=False)
        else:
            await core._dispatch_module(module_id, set_active=False)
    elif target == "clock":
        data, _ = await core._compose_monohub_data(core._module_data.get("P4", {}), force=False)
        render = main._with_display_battery_snapshot(data, *core._pending_display_battery_state())
        await core._send_prepared_bytes(core._render_bytes("clock", {"data": render}), render_mode="clock")
    elif target == "weather":
        data, _ = await core._compose_weather_data(core._module_data.get("P3", {}), force=False)
        render = main._with_display_battery_snapshot(data, *core._pending_display_battery_state())
        await core._send_prepared_bytes(core._render_bytes("weather", {"data": render}), render_mode="weather")
    elif target == "deck_status":
        await core._send_prepared_bytes(core._render_bytes("deck_status", {"data": main.get_deck_status()}))
    elif target.startswith("custom:"):
        path = Path(target.split(":", 1)[1]).expanduser()
        if not path.is_file():
            raise PreviewError(f"file not found: {path}")
        data = {"file_path": str(path), "title": options.get("title") or path.name}
        await core._send_prepared_bytes(core._render_bytes("custom_file", {"data": data}))
    elif target == "text":
        data = {"title": str(options.get("title", "")), "body": str(options.get("body", ""))}
        screen = screens.get("note")
        ctx = screens.Context(main=main, core=core, options=screens.validate_options(screen, data),
                              now=main.display_now(main.with_context({}, core.settings)))
        main._ensure_pillow()
        await core._send_prepared_bytes(core._decorate(main._prepare(core._with_battery(screen.render(ctx)))))
    elif target.startswith("screen:"):
        screen_id = target.split(":", 1)[1]
        module = screens.get(screen_id)
        validated = screens.validate_options(module, options or (core.cfg.get("screen_options") or {}).get(screen_id))
        ctx = screens.Context(main=main, core=core, options=validated,
                              now=main.display_now(main.with_context({}, core.settings)))
        main._ensure_pillow()
        await core._send_prepared_bytes(core._decorate(main._prepare(core._with_battery(module.render(ctx)))))
    else:
        raise PreviewError(f"unknown preview target {target!r}; use one of {', '.join(TARGETS)}")
