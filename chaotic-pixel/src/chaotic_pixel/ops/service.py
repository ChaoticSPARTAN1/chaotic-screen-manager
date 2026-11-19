# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Service, diagnostics, config and upstream operations."""

from __future__ import annotations

import json
import sys

from .. import __version__
from ..core import doctor as doctor_mod
from ..core import log
from ..core.registry import OpError, op
from ..core.schema import CONFIRM, obj, s_arr, s_bool, s_enum, s_int, s_num, s_obj, s_str
from ..integrations import system
from ..paths import OUR_UNIT


def _owner_of(ctx):
    return getattr(ctx, "owner", None)


@op("doctor", "Health report: interpreter, private runtime, interpreter cache, BROKEN marker, install, "
    "device access, ownership and conflicts, stock fallback viability, Decky state, tools, MCP registration, hooks "
    "and Codex hook trust, codex link, mangoapp override, root-owned leftovers. heal=true fixes our own files only: "
    "deletes a stale interpreter cache and a stale BROKEN marker and re-runs the private-runtime bootstrap "
    "(network). Never edits shared files.",
    obj({"heal": s_bool(default=False), "full": s_bool(default=True)}), local=True)
def doctor(ctx, p):
    rep = doctor_mod.run(ctx.paths, ctx.runner, owner=_owner_of(ctx), full=p["full"])
    if p["heal"]:
        rep["healed"] = doctor_mod.heal(ctx.paths, ctx.runner, rep)
        if rep["healed"]:
            rep["after"] = doctor_mod.run(ctx.paths, ctx.runner, owner=_owner_of(ctx), full=p["full"])["summary"]
    return rep


@op("logs_tail", "Recent daemon log lines (from the daemon's ring buffer, or the log file when it is down).",
    obj({"lines": s_int(minimum=1, maximum=2000, default=100), "level": s_enum(["debug", "info", "warning", "error"])}),
    read_only=True, local=True)
def logs_tail(ctx, p):
    lines = log.tail(p["lines"], p.get("level"))
    if not lines:
        try:
            lines = ctx.paths.log_file.read_text(errors="replace").splitlines()[-p["lines"]:]
        except OSError:
            lines = []
    return {"lines": lines}


@op("version", "App version, interpreter, protocol fork revision.", read_only=True, local=True)
def version(ctx, p):
    return {"version": __version__, "python": sys.version.split()[0], "interpreter": sys.executable,
            "protocol_fork": "JSAUX-PIXEL fb46dc8 (dy_frame.py, transport.py)", "dev": ctx.paths.dev}


@op("service", "Control the chaotic-pixel user service. stop/restart while Chaotic owns the panel need confirm "
    "(the panel goes dark); handback_on_stop runs the verified hand-back first and refuses the stop if it fails.",
    obj({"action": s_enum(["status", "start", "stop", "restart"]), "confirm": s_bool(default=False),
         "handback_on_stop": s_bool(default=False)}, ["action"]), local=True, destructive=True)
def service(ctx, p):
    act = p["action"]
    run = lambda *a: ctx.runner.run(["systemctl", "--user", *a], timeout=20)  # noqa: E731
    if ctx.paths.dev:
        return {"note": "dev instance: not managed by systemd", "action": act}
    if act == "status":
        return {"active": run("is-active", OUR_UNIT).text.strip(), "enabled": run("is-enabled", OUR_UNIT).text.strip(),
                "health": doctor_mod.daemon_get(ctx.paths, "/health")}
    from ..core.owner import OwnerManager
    owner = _owner_of(ctx) or OwnerManager(ctx.paths, ctx.runner)
    is_owner = owner.owner().get("owner") == "chaotic"
    if act in ("stop", "restart") and is_owner and not p["confirm"]:
        raise OpError("confirm_required", "the panel will be dark until the service starts again; stock is disabled",
                      hint="confirm: true, or handback_on_stop: true to give the panel to stock first")
    if act == "stop" and p["handback_on_stop"] and is_owner:
        res = _call_daemon(ctx, "handback", {"confirm": True})
        if not res.get("ok"):
            raise OpError("handback_failed", "hand-back failed, so the service keeps running", detail=res)
    r = run(act, OUR_UNIT)
    if not r.ok:
        raise OpError("systemctl_failed", r.err.strip())
    return {"action": act, "warning": "panel is dark until the service starts again" if act == "stop" and is_owner
            and not p["handback_on_stop"] else None}


def _call_daemon(ctx, name, params):
    from ..api.client import DaemonUnreachable, call
    try:
        return call(ctx.paths.base_url, name, params, timeout=40)
    except DaemonUnreachable as exc:
        return {"ok": False, "error": "daemon_unreachable", "message": str(exc)}


@op("wait_event", "Wait (at most 45 s) for the next event of the given types (screen, hw_upload, agent, "
    "owner_conflict, power_state, notify, ...).",
    obj({"types": s_arr(s_str()), "timeout_s": s_num(minimum=0, maximum=45, default=30)}), read_only=True)
def wait_event(app, p):
    ev = app.events.wait(p.get("types"), p["timeout_s"])
    return {"event": ev, "timed_out": ev is None}


@op("config_export", "The whole config.", read_only=True)
def config_export(app, p):
    return {"config": app.config.export()}


@op("config_import", "Validated replace of the whole config (the old file is kept as config.json.bak). "
    "settings.agent.codex_path is never taken from the import (the current value is kept; use codex_set_path). "
    "Over HTTP it needs the per-boot admin token (the CLI and MCP server send it).",
    obj({"config": s_obj(), "confirm": CONFIRM}, ["config"]), guarded=True, destructive=True, admin=True)
def config_import(app, p):
    new = json.loads(json.dumps(p["config"]))   # deep copy; the params are the caller's
    current = (app.config.settings.get("agent") or {}).get("codex_path", "")
    ignored = False
    settings = new.setdefault("settings", {})
    if isinstance(settings, dict):
        agent = settings.setdefault("agent", {})
        if isinstance(agent, dict):   # it names a program we run: only codex_set_path may change it
            ignored = agent.get("codex_path", current) != current
            agent["codex_path"] = current
    try:
        app.config.replace(new)
    except Exception as exc:
        raise OpError("invalid_config", str(exc)) from None
    app.scheduler.force()
    return {"imported": True, **({"codex_path_ignored": True, "codex_path": current or "(auto)"} if ignored else {})}


STOCK_MODULE_TO_SCREEN = {"dashboard": "dashboard", "system_performance": "system", "weather": "weather",
                          "productivity": "clock", "playtime": "playtime", "countdown": "countdown",
                          "chronograph": "stopwatch", "custom": "custom", "ai_agent": "codex_quota"}


def map_stock_settings(display: dict, refresh: dict) -> dict:
    """Stock settings (profiles.json / GET /v1/settings/display + preferences.json) -> our patch."""
    patch: dict = {}
    s = display.get("settings", display)
    if s.get("timeFormat") in ("12h", "24h"):
        patch["time_format"] = s["timeFormat"]
    unit = str(s.get("temperatureUnit", "")).lower()
    if unit.startswith("c"):
        patch["temperature_unit"] = "celsius"
    elif unit.startswith("f"):
        patch["temperature_unit"] = "fahrenheit"
    if s.get("measurementSystem") in ("metric", "imperial"):
        patch["measurement_system"] = s["measurementSystem"]
    if "timeZoneId" in s:
        patch["timezone"] = "system" if s["timeZoneId"] in ("system", "local", "", None) else s["timeZoneId"]
    if "autoDaylightSaving" in s:
        patch["auto_dst"] = bool(s["autoDaylightSaving"])
    if s.get("weatherLocation"):
        patch["weather_location"] = s["weatherLocation"]
    amb = s.get("ambient") or {}
    if amb:
        patch["ambient"] = {k2: amb[k1] for k1, k2 in (("enabled", "enabled"), ("effect", "effect"),
                                                        ("intensity", "intensity"), ("primaryColor", "primary_color"),
                                                        ("secondaryColor", "secondary_color"), ("speed", "speed"))
                            if k1 in amb}
    if "doNotDisturb" in refresh:
        patch["do_not_disturb"] = bool(refresh["doNotDisturb"])
    if "thresholdPercentagePoints" in refresh:
        patch["threshold_pp"] = int(refresh["thresholdPercentagePoints"])
    out = {"settings": patch}
    if s.get("activeModuleId") in STOCK_MODULE_TO_SCREEN:
        out["screen"] = STOCK_MODULE_TO_SCREEN[s["activeModuleId"]]
    return out


@op("import_stock_settings", "Map the stock settings (live files, else the install-time snapshot) onto ours. "
    "dry_run (default) returns the patch.", obj({"dry_run": s_bool(default=True), "source": s_enum(
        ["live", "snapshot"], default="live")}))
def import_stock_settings(app, p):
    home = app.paths.home
    if p["source"] == "live":
        prof = home / ".config/JSAUX/jsaux-matrix-daemon/profiles.json"
        pref = home / ".config/jsaux-pixel-refresh/preferences.json"
    else:
        snaps = sorted(app.paths.import_dir.glob("stock-*"))
        if not snaps:
            raise OpError("no_snapshot", "no stock snapshot under " + str(app.paths.import_dir))
        prof, pref = snaps[-1] / "profiles.json", snaps[-1] / "preferences.json"
    display = (json.loads(prof.read_text()) if prof.exists() else {}) or {}
    refresh = (json.loads(pref.read_text()) if pref.exists() else {}) or {}
    brightness = display.get("defaultBrightness")
    if isinstance(display.get("displaySettings"), dict):
        display = display["displaySettings"]
    mapped = map_stock_settings(display, refresh)
    if isinstance(brightness, int):
        mapped["brightness"] = max(0, min(100, brightness))
    if p["dry_run"]:
        return {"dry_run": True, "patch": mapped, "sources": [str(prof), str(pref)]}
    if mapped["settings"]:
        app.config.update_settings(mapped["settings"])
    if mapped.get("screen"):
        app.activate(mapped["screen"])
    if "brightness" in mapped:
        app.hw.set_brightness(mapped["brightness"])
        app.config.set("brightness", mapped["brightness"])
    return {"applied": mapped}


@op("ui_open", "Open the Chaotic Pixel UI on the local session (QML shell, Chrome app window, or browser).",
    obj({"mode": s_enum(["auto", "qml", "chrome", "browser"], default="auto")}), local=True)
def ui_open(ctx, p):
    app_launcher = ctx.paths.bin_dir / "chaotic-pixel-app"
    argv = [str(app_launcher)] + ([f"--shell={p['mode']}"] if p["mode"] != "auto" else [])
    if not app_launcher.exists():
        from ..ui import launch
        argv = [sys.executable, launch.__file__] + argv[1:]
    r = ctx.runner.start_detached(argv, unit="chaotic-pixel-ui")
    return {"started": r.ok, "argv": argv}


@op("upstream_status", "Upstream tracking summary: recorded baseline, fork commit, whether the official installer "
    "can still run (needs Decky). check=true also runs upstream/check.sh (network).",
    obj({"check": s_bool(default=False)}), read_only=True, local=True, open_world=True)
def upstream_status(ctx, p):
    from ..upstream import status
    return status(ctx.paths, ctx.runner, check=p["check"])


@op("verify_decky_free", "Read-only report of the Decky-free verification table.",
    read_only=True, local=True)
def verify_decky_free(ctx, p):
    st = doctor_mod.daemon_get(ctx.paths, "/v1/status")
    return system.verify_decky_free(ctx.paths, ctx.runner, st)


@op("decky_preflight", "Is it safe to uninstall Decky? Report only: Chaotic Pixel never stops, disables "
    "or uninstalls Decky Loader and never removes ~/homebrew.", read_only=True, local=True)
def decky_preflight(ctx, p):
    st = doctor_mod.daemon_get(ctx.paths, "/v1/status")
    rep = doctor_mod.run(ctx.paths, ctx.runner, owner=_owner_of(ctx), full=False, write=False)
    return system.decky_preflight(ctx.paths, ctx.runner, st, rep)
