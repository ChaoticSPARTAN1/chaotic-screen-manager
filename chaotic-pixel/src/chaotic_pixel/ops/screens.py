# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Screens, settings and automation operations."""

from __future__ import annotations

from ..core.automation import AUTOMATION_SCHEMA
from ..core.config import dotted_to_nested
from ..core.registry import OpError, op
from ..core.schema import SchemaError, obj, s_arr, s_bool, s_enum, s_num, s_obj, s_str, validate
from ..data import timeutil
from ..ui import theme


COLOR_PRESETS = ["#ffffff", "#000000", "#ff3b30", "#ff9500", "#ffcc00", "#34c759", "#00c7be", "#0a84ff",
                 "#5e5ce6", "#bf5af2", "#ff2d55", "#8e8e93"]


def _screen_entry(app, sid):
    s = app.screens.get(sid)
    active, _ = app.active_screen()
    params = (app.config.get("screen.params") or {}).get(sid, {})
    d = s.describe()
    # choices instead of typing (a controller in Gaming Mode has no keyboard): asset names, colour presets
    props = dict(d["params_schema"].get("properties") or {})
    if sid == "custom" and "asset" in props:
        from ..screens.content import BUILTINS
        names = list(BUILTINS) + [n for n in app.assets.names() if n not in BUILTINS]
        props["asset"] = {**props["asset"], "enum": [""] + names}
    for key in ("color", "background"):
        if key in props and props[key].get("type") == "string" and "enum" not in props[key]:
            cur = params.get(key) or props[key].get("default")
            presets = COLOR_PRESETS + ([cur] if cur and cur not in COLOR_PRESETS else [])
            props[key] = {**props[key], "enum": presets}
    d["params_schema"] = {**d["params_schema"], "properties": props}
    return {**d, "params": params, "active": sid == active}


def _check_params(app, sid, params):
    try:
        return validate(app.screens.get(sid).params_schema, params or {})
    except SchemaError as exc:
        raise OpError("invalid_params", f"params for {sid}: {exc}") from None


@op("list_screens", "Every screen (built-in and user plugins): id, name, description, parameter schema, current "
    "params, whether it is active.", read_only=True)
def list_screens(app, p):
    return {"screens": [_screen_entry(app, sid) for sid in app.screens.ids()], "load_errors": app.screens.load_errors}


@op("get_screen", "One screen entry.", obj({"id": s_str()}, ["id"]), read_only=True)
def get_screen(app, p):
    if p["id"] not in app.screens.screens:
        raise OpError("unknown_screen", p["id"], hint="list_screens shows the ids")
    return _screen_entry(app, p["id"])


@op("set_screen", "Show a screen. With duration_s it is a temporary override that ends by itself; persist=false "
    "changes it until the next restart only.",
    obj({"id": s_str(), "params": s_obj(), "duration_s": s_num(minimum=1, maximum=86400),
         "persist": s_bool(default=True)}, ["id"]), hardware=True)
def set_screen(app, p):
    sid = p["id"]
    if sid not in app.screens.screens:
        raise OpError("unknown_screen", sid, hint="list_screens shows the ids")
    params = _check_params(app, sid, p.get("params")) if "params" in p else None
    if p.get("duration_s"):
        app.scheduler.push_screen(sid, params if params is not None else
                                  (app.config.get("screen.params") or {}).get(sid, {}), p["duration_s"])
        return {"screen": sid, "temporary_s": p["duration_s"]}
    app.activate(sid, params, persist=p["persist"])
    return {"screen": sid, "persisted": p["persist"]}


@op("configure_screen", "Store params for a screen without activating it.",
    obj({"id": s_str(), "params": s_obj()}, ["id", "params"]), idempotent=True)
def configure_screen(app, p):
    if p["id"] not in app.screens.screens:
        raise OpError("unknown_screen", p["id"])
    params = _check_params(app, p["id"], p["params"])
    allp = app.config.get("screen.params") or {}
    allp[p["id"]] = params
    app.config.set("screen.params", allp)
    app.scheduler.force()
    return {"screen": p["id"], "params": params}


@op("clear_override", "Drop temporary overrides, cards and automation's in-game screen; back to the active screen.",
    hardware=True)
def clear_override(app, p):
    n = app.scheduler.clear()
    app.automation_temp = None
    return {"cleared": n}


@op("screen_cycle", "Activate the next or previous screen of the cycle list (settings.cycle_list, default: the "
    "stock-parity screens). The one implementation behind every 'next screen' trigger.",
    obj({"direction": s_enum(["next", "prev"], default="next"), "list": s_arr({"type": "string"})}), hardware=True)
def screen_cycle(app, p):
    order = p.get("list") or app.config.settings.get("cycle_list") or app.screens.parity_ids()
    order = [s for s in order if s in app.screens.screens]
    if not order:
        raise OpError("empty_cycle", "no valid screens to cycle through")
    cur, _ = app.active_screen()
    i = order.index(cur) if cur in order else -1
    nxt = order[(i + (1 if p["direction"] == "next" else -1)) % len(order)]
    app.activate(nxt, persist=True)
    return {"screen": nxt, "cycle": order}


def _with_shared_theme(app, settings: dict) -> dict:
    """``settings`` with ui_theme as the shared Chaotic file has it (changed in another app, too)."""
    shared = theme.read_shared(app.paths.shared_theme_file)
    return {**settings, "ui_theme": shared} if shared is not None else settings


@op("get_settings", "All settings, plus power, brightness, supply mode and refresh-rate override.", read_only=True)
def get_settings(app, p):
    return {"settings": _with_shared_theme(app, app.config.settings), "power": app.config.get("power"), "brightness": app.config.get("brightness"),
            "supply_mode": app.config.get("supply_mode"), "refresh_rate_override": app.config.get("refresh_rate_override")}


@op("update_settings", "Validated merge into settings. Keys may be nested objects or dotted ('agent.overlay'). "
    "See get_capabilities.settings_schema for every key.", obj({"patch": s_obj()}, ["patch"]), idempotent=True)
def update_settings(app, p):
    nested = dotted_to_nested(p["patch"])
    if "codex_path" in (nested.get("agent") or {}):   # it names a program we run (security)
        raise OpError("invalid_params", "agent.codex_path cannot be changed here",
                      hint="use codex_set_path (asks for confirmation)")
    if "timezone" in nested:
        try:
            timeutil.validate_tz(nested["timezone"])
        except ValueError as exc:
            raise OpError("invalid_params", str(exc)) from None
    try:
        settings = app.config.update_settings(nested)
    except SchemaError as exc:
        raise OpError("invalid_params", str(exc), hint="get_capabilities lists the settings schema") from None
    if "ui_theme" in nested:      # one look for every Chaotic app: write through to the shared file
        theme.save_shared(settings["ui_theme"], app.paths.shared_theme_file)
    if "brightness_range" in nested:
        app.hw.set_brightness_range(settings["brightness_range"])
    settings = _with_shared_theme(app, settings)
    if "weather_location" in nested and app.providers.get("weather"):
        app.providers.get("weather")._cache.clear()
    if nested.keys() != {"brightness_range"}:
        app.scheduler.force()
    return {"settings": settings}


@op("screens_reload", "Rescan built-in and user screen plugins (~/.config/chaotic-pixel/screens); reports load "
    "errors.")
def screens_reload(app, p):
    errors = app.screens.reload()
    app.scheduler.force()
    return {"screens": app.screens.ids(), "load_errors": errors}


@op("automation_get", "Game start/exit rules and per-app overrides, plus the recent automation log.", read_only=True)
def automation_get(app, p):
    return {"automation": app.config.get("automation"), "running_game": app.automation.app_id,
            "log": app.automation.log[-10:]}


@op("automation_set", "Replace (config) or merge (patch) the automation rules.",
    obj({"config": s_obj(), "patch": s_obj()}), idempotent=True)
def automation_set(app, p):
    cur = app.config.get("automation") or {}
    if p.get("config") is not None:
        new = p["config"]
    elif p.get("patch") is not None:
        new = {**cur, **p["patch"]}
    else:
        raise OpError("invalid_params", "give config or patch")
    try:
        new = validate(AUTOMATION_SCHEMA, new)
    except SchemaError as exc:
        raise OpError("invalid_params", str(exc)) from None
    for rule in [new.get("on_game_start")] + list((new.get("per_app") or {}).values()):
        if rule and rule.get("screen") and rule["screen"] not in app.screens.screens:
            raise OpError("unknown_screen", rule["screen"])
    app.config.set("automation", new)
    return {"automation": new}


@op("automation_apply", "Apply the rule for an app id now (stock /v1/display/profile/apply).",
    obj({"app_id": s_str()}, ["app_id"]), hardware=True)
def automation_apply(app, p):
    rule = app.automation.rule_for(p["app_id"])
    if not rule:
        raise OpError("no_rule", f"no rule for {p['app_id']} and no on_game_start rule")
    return {"applied": app.automation._apply_rule(rule)}


@op("automation_test", "Dry run: what automation would do for an app id starting or exiting.",
    obj({"app_id": s_str(), "running": s_bool()}, ["running"]), read_only=True)
def automation_test(app, p):
    return app.automation.test(p.get("app_id"), p["running"])


@op("ui_keyboard", "Ask Steam to show its on-screen keyboard (for the UI's text fields in Gaming Mode, where it "
    "does not open by itself). Steam button + X does the same by hand.", idempotent=True)
def ui_keyboard(app, p):
    import shutil
    steam = shutil.which("steam")
    if not steam:
        raise OpError("no_steam", "Steam is not installed here", hint="press the Steam button + X")
    r = app.runner.start_detached([steam, "-ifrunning", "steam://open/keyboard"])
    return {"requested": bool(r.ok)}
