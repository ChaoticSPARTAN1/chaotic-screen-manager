# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Status, device, ownership and preview operations."""

from __future__ import annotations

import time

from ..core.hw import CAP, GIF_LIMIT, HW_BRIGHTNESS_MAX
from ..core.registry import OpError, op
from ..core.schema import CONFIRM, obj, s_bool, s_enum, s_int, s_num, s_str
from ..data import procscan, timeutil
from ..gfx.canvas import HEIGHT, WIDTH, Canvas
from ..gfx.png import encode_png
from ..protocol import discovery
from . import png_result


@op("get_status", "Owner, connection, port, supply mode, power, brightness (percent and hardware byte), active "
    "screen and params, temporary view, last upload, last error, version.", read_only=True)
def get_status(app, p):
    return app.status()


@op("get_capabilities", "Panel geometry, limits (GIF bytes, brightness caps, fps caps), every screen with its "
    "parameter schema, the settings schema and selectable time zones.", read_only=True)
def get_capabilities(app, p):
    from ..core.config import SETTINGS_SCHEMA
    return {"width": WIDTH, "height": HEIGHT, "gif_max_bytes": GIF_LIMIT, "brightness_caps": CAP,
            "hw_brightness_max": HW_BRIGHTNESS_MAX, "bright_animation_max_fps": 8, "weak_supply_min_delay_ms": 250,
            "screens": [s.describe() for s in app.screens.screens.values()], "settings_schema": SETTINGS_SCHEMA,
            "time_zones": timeutil.zone_choices(), "max_assets": 32, "max_source_bytes": 100 << 20}


@op("list_ports", "Allowlisted serial devices (VID/PID, bus port, supply mode) found in sysfs. Never opens a "
    "device.", read_only=True, local=True)
def list_ports(ctx, p):
    return {"ports": [{**d.as_dict(), "supply": discovery.supply_mode_for(d.bus_port)}
                      for d in discovery.list_allowlisted()]}


@op("connect", "Try to open the panel now (only if Chaotic Pixel owns it; see owner_status).",
    obj({"port": s_str("ignored unless this is a dev instance")}), hardware=True)
def connect(app, p):
    ok, reason = app.owner.may_open()
    if not ok:
        raise OpError("not_owner", reason, hint="run takeover confirm=true to drive the panel")
    app.hw.reconnect_now()
    return {"requested": True}


@op("disconnect", "Release the serial port and stay in shadow mode. While Chaotic Pixel owns the panel this "
    "darkens it, so confirm: true is required.", obj({"blank": s_bool(default=True), "confirm": CONFIRM}),
    hardware=True, destructive=True)
def disconnect(app, p):
    if app.owner.owner().get("owner") == "chaotic" and not p.get("confirm"):
        raise OpError("confirm_required", "disconnect darkens the panel while Chaotic Pixel owns it",
                      hint="call again with confirm: true")
    if p.get("blank", True):
        app.hw.set_sleeping(True)
    app.hw.disconnect("disconnect op")
    app.hw.state.sleeping = False
    return {"warning": "the panel stays dark until connect (or a daemon restart)"}


@op("owner_status", "Who drives the panel: owner, conflicts, stock unit active/enabled, stock processes, tty "
    "holders (unknown holders are user-space processes of another uid, e.g. root, shown as a count plus a few "
    "examples; full=true lists them all).", obj({"full": s_bool(default=False)}), read_only=True)
def owner_status(app, p):
    o = app.owner.owner()
    tty = app.owner.holders()
    if not p.get("full"):
        tty = {"holders": tty["holders"], "unknown": procscan.summarize_unknown(tty["unknown"])}
    return {"owner": o.get("owner"), "marker_valid": app.owner.marker_valid(), "conflict": app.owner.conflict,
            "stock": app.owner.stock_state(), "tty": tty, "device": app.owner.device(),
            "takeover": o.get("takeover"), "connected": app.hw.state.connected}


def _first_frame(app):
    """power on and brightness byte 5 (sent on connect), a dim test frame, then the
    configured brightness and the active screen."""
    from ..core.hw import Content
    c = Canvas()
    c.rect(0, 0, 64, 54, (24, 0, 24), fill=False)
    c.rect(28, 23, 8, 8, (24, 24, 24))
    before = app.hw.state.uploads
    app.hw.show(Content.still(c, "takeover test frame"), force=True)
    deadline = time.monotonic() + 5
    while app.hw.state.uploads == before and time.monotonic() < deadline:
        time.sleep(0.05)
    app.hw.set_brightness(app.hw.brightness)
    app.scheduler.force()


@op("takeover", "Take the panel from the stock JSAUX daemon: disables and stops jsaux-matrix-hub, writes the "
    "take-over marker, opens the port and shows a dim test frame. If the panel cannot be opened the verified "
    "hand-back runs automatically.", obj({"confirm": CONFIRM}), guarded=True, destructive=True, hardware=True)
def takeover(app, p):
    return app.owner.takeover(app.hw, first_frame=lambda: _first_frame(app))


@op("handback", "Give the panel back to the stock daemon, verified: preflight (refuses if stock is not viable "
    "unless force), start stock, wait up to 20 s for /health and connected, then commit. If stock never connects "
    "Chaotic Pixel takes the panel again and reports stock_not_connected.",
    obj({"confirm": CONFIRM, "force": s_bool(default=False), "stop_service": s_bool(default=False)}),
    guarded=True, destructive=True, hardware=True)
def handback(app, p):
    res = app.owner.handback(app.hw, force=p["force"], stop_service=p["stop_service"])
    if not res.get("ok"):
        raise OpError(res["error"], res["message"], journal=res.get("journal", ""))
    return res


@op("stock_fallback_check", "Read-only preflight of the stock fallback: unit present, daemon executable, ldd -r "
    "clean for the daemon, gate library and offscreen plugin, stock version, Decky-installer note.",
    read_only=True, local=True)
def stock_fallback_check(ctx, p):
    from ..core.owner import OwnerManager
    owner = getattr(ctx, "owner", None) or OwnerManager(ctx.paths, ctx.runner)
    return owner.stock_viable()


@op("set_power", "Panel output on or off (persisted).", obj({"on": s_bool()}, ["on"]), hardware=True,
    idempotent=True)
def set_power(app, p):
    app.hw.set_power(p["on"])
    app.config.set("power", p["on"])
    return {"power": p["on"]}


@op("set_brightness", "Brightness 0-100 percent (persisted). Returns the hardware byte: weak supply caps at 30, "
    "strong at 80; non-zero values are at least 5.", obj({"percent": s_int(minimum=0, maximum=100)}, ["percent"]),
    hardware=True, idempotent=True)
def set_brightness(app, p):
    hw_byte = app.hw.set_brightness(p["percent"])
    app.config.set("brightness", p["percent"])
    return {"percent": p["percent"], "hw_brightness": hw_byte, "supply_mode": app.hw.supply}


@op("set_supply_mode", "USB supply mode for the brightness cap: auto (by bus port), weak (30) or strong (80).",
    obj({"mode": s_enum(["auto", "weak", "strong"])}, ["mode"]), hardware=True, idempotent=True)
def set_supply_mode(app, p):
    app.hw.set_supply_mode(p["mode"])
    app.config.set("supply_mode", p["mode"])
    return {"supply_mode": app.hw.supply, "hw_brightness": app.hw.hw_byte()}


@op("set_refresh_rate_override", "Value shown in the FPS field when no game runs (0 = auto-detect).",
    obj({"hz": s_num(minimum=0, maximum=360)}, ["hz"]), idempotent=True)
def set_refresh_rate_override(app, p):
    app.config.set("refresh_rate_override", p["hz"])
    prov = app.providers.get("fps")
    if prov:
        prov._refresh_at = 0
    return {"hz": p["hz"]}


@op("set_fps_sources", "Turn FPS sources on or off: mangohud, gamescope_control (Gaming Mode frame timing), "
    "x_present. Omitted ones are unchanged. Takes hold on the next poll (about 1 s), no restart; a disabled "
    "source shows as 'disabled (config)' in fps_debug. CHAOTIC_PIXEL_FPS_SOURCES in a process's environment "
    "wins over this for that process.",
    obj({"mangohud": s_bool(), "gamescope_control": s_bool(), "x_present": s_bool()}), idempotent=True)
def set_fps_sources(app, p):
    from ..core.config import FPS_SOURCES_SCHEMA
    from ..core.schema import validate
    cur = dict(app.config.get("fps_sources") or {})
    cur.update({k: bool(p[k]) for k in ("mangohud", "gamescope_control", "x_present") if p.get(k) is not None})
    cur = validate(FPS_SOURCES_SCHEMA, cur)
    app.config.set("fps_sources", cur)
    return {"fps_sources": cur}


@op("power_state_get", "Whether the panel is blanked for sleep.", read_only=True)
def power_state_get(app, p):
    return {"sleeping": app.sleeping}


@op("power_state_set", "Force the sleep-blank state (true blanks, false restores). Saved settings are unchanged.",
    obj({"sleeping": s_bool()}, ["sleeping"]), hardware=True)
def power_state_set(app, p):
    app.set_sleeping(p["sleeping"])
    return {"sleeping": p["sleeping"]}


@op("refresh_now", "Re-render and re-upload the active (or named) screen now, bypassing dedupe.",
    obj({"screen": s_str()}), hardware=True)
def refresh_now(app, p):
    if p.get("screen"):
        if p["screen"] not in app.screens.screens:
            raise OpError("unknown_screen", p["screen"])
        app.activate(p["screen"], persist=False)
    app.scheduler.force()
    app.hw._last_sent_sha = None
    return {"refreshed": True}


@op("get_preview", "PNG of what the panel shows (or would show in shadow mode). Waits up to 2 s for a "
    "just-requested view change (set_screen, show_*) to render; 'pending': true means the frames may still be the "
    "previous view, so ask again.",
    obj({"scale": s_int(minimum=1, maximum=16, default=8), "frame": s_int(minimum=0)}), read_only=True, image=True)
def get_preview(app, p):
    fresh = app.scheduler.wait_rendered(2.0)
    content = app.hw.current
    view = dict(app.scheduler.last_view)
    view.pop("badge", None)
    if content is None:
        return png_result(encode_png(Canvas(), p["scale"]), frames=0, pending=not fresh, view=view)
    i = min(p.get("frame") or 0, len(content.frames) - 1)
    return png_result(encode_png(content.frames[i], p["scale"]), frames=len(content.frames), frame=i,
                      label=content.label, pending=not fresh, view=view)
