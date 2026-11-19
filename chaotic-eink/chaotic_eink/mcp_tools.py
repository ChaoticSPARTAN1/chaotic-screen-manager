# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The MCP tool table (``TOOLS``): schema, annotations, RPC mapping and handler per tool.

Kept separate from the stdio transport so the CLI, ``agentcfg`` (destructive tool list
for permission levels) and the coverage test can import it without starting a server.
Stdlib only.

Time budget: no call blocks longer than ``wait_sec`` (default 45, max 240).
**J** tools run as daemon jobs (deduplicated, so a retry never starts a second BLE
transfer) or as local transient-unit jobs, and return ``{"pending": true, "job_id"}``
when the budget runs out; ``eink_wait`` picks them up.
"""
from __future__ import annotations

import base64
import json
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from . import paths
from .client import Client, DaemonUnavailable, RpcError

DEFAULT_WAIT = 45.0
MAX_WAIT = 240.0
RESPONSE_CAP = 60_000

RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
W = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
WI = {**W, "idempotentHint": True}
D = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}


def _ow(annotations: dict) -> dict:
    return {**annotations, "openWorldHint": True}


class ToolError(RuntimeError):
    """Reported to the agent as ``isError: true``."""


@dataclass
class Result:
    data: Any = None
    image_png: Optional[bytes] = None


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    annotations: dict
    targets: list                     # [(rpc or "cli:<path>", "primary"|"alias")]
    handler: Callable[["Ctx", dict], Any]
    required: list = field(default_factory=list)
    job: bool = False

    def schema(self) -> dict:
        props = dict(self.params)
        if self.job:
            props["wait_sec"] = {"type": "number", "description": f"max seconds to wait (default {int(DEFAULT_WAIT)}, max {int(MAX_WAIT)})"}
        return {"type": "object", "properties": props, "required": list(self.required), "additionalProperties": False}

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "inputSchema": self.schema(),
                "annotations": dict(self.annotations)}


class Ctx:
    def __init__(self, client: Client | None = None):
        self.client = client or Client(timeout=20)

    def rpc(self, method: str, *args, timeout: float | None = None, **kwargs):
        try:
            return self.client.rpc(method, *args, timeout=timeout, **kwargs)
        except DaemonUnavailable as error:
            raise ToolError(f"{error}. The daemon is not running; call eink_doctor (works offline) "
                            "or eink_handoff owner=status") from error
        except RpcError as error:
            raise ToolError(str(error)) from error

    def job(self, method: str, args: list | None, kwargs: dict | None, wait_sec: float) -> dict:
        wait_sec = max(0.0, min(float(wait_sec if wait_sec is not None else DEFAULT_WAIT), MAX_WAIT))
        start = self.rpc("chaotic_job_start", method, args or [], kwargs or {})
        return self.wait(start["job_id"], wait_sec, deduplicated=start.get("deduplicated", False))

    def wait(self, job_id: str, wait_sec: float, *, deduplicated: bool = False) -> dict:
        deadline = time.monotonic() + max(0.0, min(float(wait_sec), MAX_WAIT))
        while True:
            remaining = deadline - time.monotonic()
            try:
                status = self.client.rpc("chaotic_job_status", job_id, max(0.0, min(remaining, 45.0)),
                                         timeout=min(max(remaining, 0), 45.0) + 10)
            except RpcError:
                return local_job_wait(job_id, max(0.0, remaining))
            except DaemonUnavailable:
                return local_job_wait(job_id, max(0.0, remaining))
            if status.get("state") != "running":
                if status.get("state") == "error":
                    raise ToolError(f"job {job_id} failed: {status.get('error')}")
                return {"job_id": job_id, "state": status["state"], "result": status.get("result"),
                        "deduplicated": deduplicated}
            if remaining <= 0:
                return {"pending": True, "job_id": job_id, "progress": status.get("progress"),
                        "hint": "call eink_wait with this job_id"}


def local_job_wait(job_id: str, wait_sec: float) -> dict:
    from . import localjobs
    try:
        data = localjobs.wait(job_id, wait_sec)
    except KeyError as error:
        raise ToolError(str(error)) from error
    if data.get("state") == "running":
        return {"pending": True, "job_id": job_id, "progress": data.get("progress"), "hint": "call eink_wait"}
    if data.get("state") == "error":
        raise ToolError(f"job {job_id} failed: {data.get('error')}")
    return {"job_id": job_id, "state": data.get("state"), "result": data.get("result")}


def local_job(argv: list[str], wait_sec: float | None) -> dict:
    from . import localjobs
    try:
        started = localjobs.start(argv)
    except localjobs.LocalJobError as error:
        raise ToolError(str(error)) from error
    result = local_job_wait(started["job_id"], min(float(wait_sec if wait_sec is not None else DEFAULT_WAIT), MAX_WAIT))
    result.setdefault("deduplicated", started.get("deduplicated", False))
    return result


TOOLS: dict[str, Tool] = {}


def tool(name, description, annotations, targets, *, params=None, required=(), job=False):
    def register(fn):
        TOOLS[name] = Tool(name, description, params or {}, annotations, list(targets), fn, list(required), job)
        return fn
    return register


def rpc_tool(name, method, description, annotations, *, params=None, required=(), job=False,
             args: Callable[[dict], tuple] = lambda a: ((), {}), extra_targets=()):
    targets = [(method, "primary"), *extra_targets]

    def handler(ctx: Ctx, a: dict):
        positional, keywords = args(a)
        if job:
            return ctx.job(method, list(positional), dict(keywords), a.get("wait_sec", DEFAULT_WAIT))
        return ctx.rpc(method, *positional, **keywords)

    TOOLS[name] = Tool(name, description, params or {}, annotations, targets, handler, list(required), job)


S, I, B, N, O, A = ({"type": "string"}, {"type": "integer"}, {"type": "boolean"}, {"type": "number"},
                    {"type": "object"}, {"type": "array"})


def _d(schema: dict, description: str, **extra) -> dict:
    return {**schema, "description": description, **extra}


# ---------------------------------------------------------------------------------------
# Status and lifecycle
# ---------------------------------------------------------------------------------------
rpc_tool("eink_status", "get_status", "Panel connection status, device, battery, last error.", RO)
rpc_tool("eink_control_state", "get_control_state", "Full control state (mode, modules, rotation, photo frame).", RO)
rpc_tool("eink_info", "chaotic_info", "Chaotic versions, runtime, owner, dry-run/standby, refresh policy, badge, paths.", RO)
rpc_tool("eink_daemon_doctor", "chaotic_doctor", "In-daemon health view (transport, standby, connection, sys.path).",
         RO, params={"fix": _d(B, "start a reconnect when disconnected")}, args=lambda a: ((), {"fix": bool(a.get("fix", False))}))
rpc_tool("eink_events", "chaotic_events", "Recent daemon events (progress, display_state, status, control-state, agent); long-poll.",
         RO, params={"since_seq": I, "wait_sec": _d(N, "long-poll up to 45 s"), "limit": I},
         args=lambda a: ((), {"since_seq": int(a.get("since_seq", 0)), "wait_sec": float(a.get("wait_sec", 0)),
                              "limit": int(a.get("limit", 200))}))
rpc_tool("eink_job_start", "chaotic_job_start", "Run any whitelisted daemon RPC as a background job; returns job_id.",
         D, params={"method": S, "args": A, "kwargs": O}, required=("method",),
         args=lambda a: ((a["method"], a.get("args") or [], a.get("kwargs") or {}), {}))
rpc_tool("eink_ui_surface_signals", "get_ui_surface_signals", "Upstream UI-surface signals (which UIs are open).", RO)


@tool("eink_health", "health.json attention items plus daemon health (works with the daemon down).", RO,
      [("cli:health", "primary")])
def _health(ctx: Ctx, a: dict):
    from . import health
    out = {"health_file": health.read()}
    try:
        out["daemon"] = ctx.client.health()
    except (DaemonUnavailable, RpcError, ValueError) as error:
        out["daemon"] = {"reachable": False, "error": str(error)}
    return out


@tool("eink_version", "Installed version plus the daemon's chaotic_info when reachable.", RO,
      [("chaotic_info", "alias"), ("cli:version", "primary")])
def _version(ctx: Ctx, a: dict):
    from . import __version__
    try:
        installed = (paths.app_dir() / "VERSION").read_text().strip()
    except OSError:
        installed = None
    out = {"package": __version__, "installed": installed}
    try:
        info = ctx.client.rpc("chaotic_info", timeout=5)
        out["daemon"] = {k: info.get(k) for k in ("chaotic_version", "upstream_version", "python", "abi", "dry_run")}
    except (DaemonUnavailable, RpcError):
        out["daemon"] = None
    return out


@tool("eink_doctor", "Health checks. No flags: read-only, offline, ~20 s. Any flag runs a local job "
      "(fix / prefetch). retire_stock needs confirm=true (the user's OK).", D,
      [("cli:doctor", "primary"), ("cli:maint", "alias")],
      params={"fix": B, "retire_stock": B, "retire_icons": B, "prefetch_next_abi": B,
              "prefetch_private_python": B, "confirm": B}, job=True)
def _doctor(ctx: Ctx, a: dict):
    flags = [f for f in ("fix", "retire_stock", "retire_icons", "prefetch_next_abi", "prefetch_private_python") if a.get(f)]
    if not flags:
        from .doctor import run_checks
        return run_checks(fix=False)
    if a.get("retire_stock") and not a.get("confirm"):
        raise ToolError("retire_stock changes the stock app's launchers: ask the user, then call again with confirm=true")
    argv = ["doctor"] + [f"--{f.replace('_', '-')}" for f in flags if f != "retire_icons"]
    if a.get("retire_icons"):
        argv.append("--icons")
    return local_job(argv, a.get("wait_sec"))


@tool("eink_handoff", "Panel ownership: status (immediate), chaotic or stock (local job, up to ~5 min).", D,
      [("cli:handoff", "primary")],
      params={"owner": _d(S, "chaotic | stock | status", enum=["chaotic", "stock", "status"]),
              "reimport_settings": B}, required=("owner",), job=True)
def _handoff(ctx: Ctx, a: dict):
    owner = a.get("owner")
    if owner == "status":
        from .handoff import status
        return status()
    if owner not in ("chaotic", "stock"):
        raise ToolError("owner must be chaotic, stock or status")
    _refuse_real_systemd_in_scratch()
    argv = ["handoff", owner] + (["--reimport-settings"] if a.get("reimport_settings") and owner == "chaotic" else [])
    return local_job(argv, a.get("wait_sec"))


def _refuse_real_systemd_in_scratch() -> None:
    from . import sysd
    try:
        sysd.check_allowed(("stop", paths.STOCK_SERVICE_UNIT))
    except sysd.RealSystemdRefused as error:
        raise ToolError(str(error)) from error


@tool("eink_decky_preflight", "Read-only Decky-removal readiness check (writes nothing). Decky is never removed by agents.",
      RO, [("cli:decky-preflight", "primary")])
def _preflight(ctx: Ctx, a: dict):
    from .handoff import decky_preflight
    return decky_preflight()


@tool("eink_stock_settings_backup", "Copy the stock JSAUX settings into ~/.config/chaotic-eink/stock-settings-backup-<date>.",
      WI, [("cli:decky-preflight --backup", "primary")])
def _backup(ctx: Ctx, a: dict):
    from .handoff import stock_settings_backup
    return stock_settings_backup()


@tool("eink_service", "systemctl --user start|stop|restart|status chaotic-eink-daemon.", D, [("cli:service", "primary")],
      params={"action": _d(S, "start | stop | restart | status", enum=["start", "stop", "restart", "status"])},
      required=("action",))
def _service(ctx: Ctx, a: dict):
    action = a.get("action")
    if action not in ("start", "stop", "restart", "status"):
        raise ToolError("action must be start, stop, restart or status")
    if action == "status":
        from .handoff import unit_show
        return unit_show(paths.SERVICE_UNIT, "ActiveState", "SubState", "MainPID", "UnitFileState", "ExecMainStatus")
    from . import sysd
    from .handoff import systemctl
    try:
        proc = systemctl(action, paths.SERVICE_UNIT)
    except sysd.RealSystemdRefused as error:
        raise ToolError(str(error)) from error
    return {"returncode": proc.returncode, "stderr": proc.stderr.strip()}


@tool("eink_logs", "Last daemon journal lines.", RO, [("cli:logs", "primary")], params={"lines": I})
def _logs(ctx: Ctx, a: dict):
    lines = max(1, min(int(a.get("lines", 80)), 500))
    proc = subprocess.run(["journalctl", "--user", "-u", paths.SERVICE_UNIT, "-n", str(lines), "--no-pager", "-o", "short-iso"],
                          capture_output=True, text=True, timeout=20)
    return proc.stdout[-RESPONSE_CAP:]


@tool("eink_job_status", "Status of a daemon or local job.", RO, [("chaotic_job_status", "primary"), ("cli:job", "alias")],
      params={"job_id": S}, required=("job_id",))
def _job_status(ctx: Ctx, a: dict):
    try:
        return ctx.client.rpc("chaotic_job_status", a["job_id"], 0)
    except (DaemonUnavailable, RpcError):
        from . import localjobs
        try:
            return localjobs.status(a["job_id"])
        except KeyError as error:
            raise ToolError(str(error)) from error


@tool("eink_wait", "Wait for a job (daemon or local) up to wait_sec; returns its result or pending.", RO,
      [("chaotic_job_status", "alias")], params={"job_id": S}, required=("job_id",), job=True)
def _wait(ctx: Ctx, a: dict):
    return ctx.wait(a["job_id"], a.get("wait_sec", DEFAULT_WAIT))


@tool("eink_steam_shortcut", "Steam non-Steam shortcut for the Chaotic menu. install/uninstall stop and restart Steam: "
      "need confirm=true (the user's OK) unless dry_run.", D, [("cli:steam-shortcut", "primary")],
      params={"action": _d(S, "status | install | uninstall", enum=["status", "install", "uninstall"]),
              "dry_run": B, "confirm": B}, required=("action",), job=True)
def _steam(ctx: Ctx, a: dict):
    from .tools import add_steam_shortcut as shortcut
    action = a.get("action")
    if action == "status":
        return shortcut.status()
    if action not in ("install", "uninstall"):
        raise ToolError("action must be status, install or uninstall")
    if a.get("dry_run"):
        result = shortcut.apply(install=action == "install", vdf=None, dry_run=True)
        return result
    if not a.get("confirm"):
        raise ToolError("this stops and restarts Steam: ask the user, then call again with confirm=true")
    return local_job(["steam-shortcut", action], a.get("wait_sec"))


@tool("eink_mcp_status", "Registration and permission level of this server in Claude Code and Codex (read-only).", RO,
      [("cli:mcp status", "primary")])
def _mcp_status(ctx: Ctx, a: dict):
    from .agentcfg import mcp_status
    return mcp_status()


# ---------------------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------------------
rpc_tool("eink_scan", "scan", "Scan for JSAUX E-INK panels (about 15 s).", W, job=True)
rpc_tool("eink_set_power", "set_connection_enabled", "Turn the panel connection on or off.", D,
         params={"enabled": B}, required=("enabled",), job=True, args=lambda a: ((bool(a["enabled"]),), {}))
rpc_tool("eink_disconnect", "disconnect", "Disconnect the panel.", D, job=True)
rpc_tool("eink_desktop_disconnect", "desktop_disconnect", "Release the panel from a desktop-app session.", D, job=True)


@tool("eink_connect", "Connect to a panel; empty address = the saved one.", W, [("connect", "primary")],
      params={"address": S}, job=True)
def _connect(ctx: Ctx, a: dict):
    address = str(a.get("address") or "").strip()
    if not address:
        address = str((ctx.rpc("get_settings") or {}).get("device_address") or "")
        if not address:
            raise ToolError("no saved panel address; run eink_scan first")
    return ctx.job("connect", [address], {}, a.get("wait_sec", DEFAULT_WAIT))


# ---------------------------------------------------------------------------------------
# Screens and content
# ---------------------------------------------------------------------------------------
SHOW = {"dashboard": ("send_dashboard", []), "clock": ("send_clock", []), "weather": ("send_weather", [0, 0]),
        "performance": ("send_module", [2]), "calendar": ("send_module", [5]), "game": ("send_module", [1]),
        "photo": ("send_module", [6]), "agent": ("send_module", [7])}


@tool("eink_show", "Show a stock screen.", _ow(W), [("send_module", "alias"), ("send_dashboard", "alias"),
                                                   ("send_clock", "alias"), ("send_weather", "alias")],
      params={"screen": _d(S, "stock screen", enum=list(SHOW))}, required=("screen",), job=True)
def _show(ctx: Ctx, a: dict):
    if a.get("screen") not in SHOW:
        raise ToolError(f"screen must be one of {', '.join(SHOW)}")
    method, args = SHOW[a["screen"]]
    return ctx.job(method, args, {}, a.get("wait_sec", DEFAULT_WAIT))


rpc_tool("eink_send_module", "send_module", "Show upstream module 0-7.", W, params={"module_id": _d(I, "0..7")},
         required=("module_id",), job=True, args=lambda a: ((int(a["module_id"]),), {}))
rpc_tool("eink_send_dashboard", "send_dashboard", "Show the composite dashboard.", W, job=True)
rpc_tool("eink_send_clock", "send_clock", "Show the clock.", W, job=True)
rpc_tool("eink_send_weather", "send_weather", "Show weather (0,0 = configured location).", _ow(W),
         params={"latitude": N, "longitude": N}, job=True,
         args=lambda a: ((float(a.get("latitude", 0)), float(a.get("longitude", 0))), {}))
rpc_tool("eink_send_deck_status", "send_deck_status", "Show the legacy deck-status card.", W, job=True)
rpc_tool("eink_refresh", "refresh_now", "Re-render and send the current screen now.", W, job=True)
rpc_tool("eink_push_image", "chaotic_push_image", "Push an image (path or base64 <=1 MB), fitted and dithered to 648x480 1-bit. "
         "hold=true keeps it as the selected custom image.", W,
         params={"path": S, "image_base64": S, "fit": _d(S, "contain | cover | stretch", enum=["contain", "cover", "stretch"]),
                 "dither": B, "hold": B}, job=True,
         args=lambda a: ((), {k: a[k] for k in ("path", "image_base64", "fit", "dither", "hold") if k in a}))
rpc_tool("eink_push_text", "chaotic_push_text", "Show a title + body note (hold=true keeps it on the panel).", W,
         params={"title": S, "body": S, "hold": B}, required=("title", "body"), job=True,
         args=lambda a: ((str(a["title"]), str(a["body"])), {"hold": bool(a.get("hold", True))}))
rpc_tool("eink_send_image_path", "send_image", "Upstream: send an image file as-is (no hold).", W,
         params={"path": S}, required=("path",), job=True, args=lambda a: ((a["path"],), {}))
rpc_tool("eink_list_screens", "chaotic_list_screens", "List Chaotic screens and their options.", RO)
rpc_tool("eink_show_screen", "chaotic_show_screen", "Activate a Chaotic screen (e.g. note) with options.", W,
         params={"screen_id": S, "options": O}, required=("screen_id",), job=True,
         args=lambda a: ((a["screen_id"], a.get("options") or {}), {}))
rpc_tool("eink_clear_screen", "chaotic_clear_screen", "Leave the Chaotic screen and restore the previous stock target.", W,
         job=True)


def _image_result(ctx: Ctx, info: dict) -> Result:
    data = Path(info["path"]).read_bytes() if info.get("path") and Path(info["path"]).exists() else None
    return Result(info, data)


@tool("eink_preview", "Render a target without touching the panel or any state; returns the PNG. Targets: dashboard, "
      "clock, weather, deck_status, module:0..7, custom:<path>, text (options title/body), screen:<id>.", RO,
      [("chaotic_preview", "primary")], params={"target": S, "options": O}, required=("target",))
def _preview(ctx: Ctx, a: dict):
    info = ctx.rpc("chaotic_preview", a["target"], a.get("options") or {}, timeout=120)
    return _image_result(ctx, info)


@tool("eink_last_frame", "The last frame sent to the panel (PNG) with its metadata.", RO, [("chaotic_last_frame", "primary")])
def _last_frame(ctx: Ctx, a: dict):
    return _image_result(ctx, ctx.rpc("chaotic_last_frame"))


# ---------------------------------------------------------------------------------------
# Modes, scheduling, settings, refresh rate
# ---------------------------------------------------------------------------------------
rpc_tool("eink_get_settings", "get_settings", "Upstream settings.", RO)
rpc_tool("eink_save_settings", "save_settings", "Save upstream settings (upstream setting keys).", W, params={"values": O},
         required=("values",), job=True, args=lambda a: ((a["values"],), {}))
rpc_tool("eink_set_mode", "set_mode", "Upstream display mode.", W,
         params={"mode": _d(S, "deck_status | timeline | clock | weather | carousel | custom | dashboard | module",
                            enum=["deck_status", "timeline", "clock", "weather", "carousel", "custom", "dashboard", "module"]),
                 "interval": I}, required=("mode",), job=True,
         args=lambda a: ((a["mode"], int(a.get("interval", 5))), {}))
rpc_tool("eink_set_auto_refresh", "set_auto_refresh", "Scheduled refresh on/off (an explicit off sticks).", WI,
         params={"enabled": B}, required=("enabled",), job=True, args=lambda a: ((bool(a["enabled"]),), {}))
rpc_tool("eink_set_timeline_sec", "set_timeline_sec", "Slide interval 300-3600 s.", WI, params={"seconds": I},
         required=("seconds",), job=True, args=lambda a: ((int(a["seconds"]),), {}))
rpc_tool("eink_get_rotation", "chaotic_get_rotation", "Module rotation state.", RO)
rpc_tool("eink_set_rotation", "chaotic_set_rotation", "Module rotation: enabled, minutes (5-60), items module:N.", W,
         params={"enabled": B, "minutes": I, "module_ids": {"type": "array", "items": I},
                 "items": {"type": "array", "items": S}}, required=("enabled",), job=True,
         extra_targets=[("save_settings", "alias")],
         args=lambda a: ((bool(a["enabled"]), int(a.get("minutes", 5)),
                          a.get("items") if a.get("items") is not None else
                          ([f"module:{m}" for m in a["module_ids"]] if a.get("module_ids") is not None else None)), {}))
rpc_tool("eink_get_config", "chaotic_get_config", "Chaotic config (refresh, agent badge, game policy, …).", RO)
rpc_tool("eink_set_config", "chaotic_set_config", "Validated merge into Chaotic config.", WI, params={"values": O},
         required=("values",), args=lambda a: ((a["values"],), {}))
rpc_tool("eink_get_refresh", "chaotic_get_refresh", "Refresh policy and the effective cadence for the current screen.", RO)
rpc_tool("eink_set_refresh", "chaotic_set_refresh", "Refresh rate: mode scheduled|fast, live_interval_sec (10-3600, stock 60), "
         "in_game_interval_sec, fast_min_gap_sec.", WI,
         params={"mode": _d(S, "scheduled | fast", enum=["scheduled", "fast"]), "live_interval_sec": I,
                 "in_game_interval_sec": I, "fast_min_gap_sec": I},
         args=lambda a: ((), {k: a[k] for k in ("mode", "live_interval_sec", "in_game_interval_sec", "fast_min_gap_sec") if k in a}))


@tool("eink_set_game_time_mode", "Game Time module mode.", WI, [("save_settings", "alias")],
      params={"mode": _d(S, "time | poster | auto", enum=["time", "poster", "auto"])}, required=("mode",), job=True)
def _game_time(ctx: Ctx, a: dict):
    return ctx.job("save_settings", [{"game_time_display_mode": a["mode"]}], {}, a.get("wait_sec", DEFAULT_WAIT))


@tool("eink_get_display_options", "Display options, filtered here (the raw payload is ~1 MB). No section: summary. "
      "section zones|weather_locations + query/offset/limit (<=200).", RO, [("get_display_options", "primary")],
      params={"section": _d(S, "'' | zones | weather_locations"), "query": S, "offset": I, "limit": I})
def _display_options(ctx: Ctx, a: dict):
    return filter_display_options(ctx.rpc("get_display_options", timeout=60), a)


def filter_display_options(raw: dict, a: dict) -> dict:
    section = str(a.get("section") or "")
    large = {k: v for k, v in raw.items() if len(json.dumps(v, default=str)) > 4000}
    if not section:
        summary = {k: v for k, v in raw.items() if k not in large}
        summary["sections"] = {k: _section_size(v) for k, v in large.items()}
        return summary
    if section not in raw:
        raise ToolError(f"unknown section {section!r}; have {', '.join(sorted(raw))}")
    value = raw[section]
    extra = {}
    if isinstance(value, dict):
        list_key = max((k for k, v in value.items() if isinstance(v, list)), default=None,
                       key=lambda k: len(value[k]))
        extra = {k: v for k, v in value.items() if k != list_key and len(json.dumps(v, default=str)) < 2000}
        items = value.get(list_key, []) if list_key else []
    else:
        items = value if isinstance(value, list) else [value]
    query = str(a.get("query") or "").casefold()
    if query:
        items = [i for i in items if query in json.dumps(i, ensure_ascii=False).casefold()]
    offset = max(0, int(a.get("offset", 0)))
    limit = max(1, min(int(a.get("limit", 50)), 200))
    return {"section": section, "total": len(items), "offset": offset, "items": items[offset:offset + limit], **extra}


def _section_size(value) -> dict:
    if isinstance(value, list):
        return {"items": len(value)}
    if isinstance(value, dict):
        return {k: len(v) for k, v in value.items() if isinstance(v, list)}
    return {}


# ---------------------------------------------------------------------------------------
# Weather, photo frame, assets
# ---------------------------------------------------------------------------------------
rpc_tool("eink_get_ip_location", "get_ip_location", "Detected IP location (cached upstream).", _ow(RO))
rpc_tool("eink_weather_location_options", "get_weather_location_options", "Offline country/city catalog, paged.", RO,
         params={"country_code": S, "query": S, "offset": I, "limit": I, "language": S},
         args=lambda a: ((a.get("country_code", ""), a.get("query", ""), int(a.get("offset", 0)),
                          min(int(a.get("limit", 40)), 200), a.get("language", "en")), {}))
rpc_tool("eink_search_weather_locations", "search_weather_locations", "Online city search.", _ow(RO),
         params={"query": S, "language": S, "country_code": S}, required=("query",),
         args=lambda a: ((a["query"], a.get("language", "en"), a.get("country_code", "")), {}))
rpc_tool("eink_photo_set_folder", "set_photo_frame_folder", "Use a folder for the photo frame.", W,
         params={"folder_path": S}, required=("folder_path",), job=True, args=lambda a: ((a["folder_path"],), {}))
rpc_tool("eink_photo_import", "import_photo_frame_asset", "Import an image into the photo frame.", W,
         params={"source_path": S}, required=("source_path",), job=True, args=lambda a: ((a["source_path"],), {}))
rpc_tool("eink_photo_list", "list_photo_frame_files", "Photo-frame files.", RO)
rpc_tool("eink_photo_exclude", "exclude_photo_frame_file", "Exclude a photo-frame file.", D, params={"path": S},
         required=("path",), job=True, args=lambda a: ((a["path"],), {}))
rpc_tool("eink_photo_select", "set_photo_frame_selected_file", "Select a photo-frame file.", WI, params={"path": S},
         required=("path",), args=lambda a: ((a["path"],), {}))
rpc_tool("eink_photo_next", "send_next_photo_frame_file", "Show the next photo.", W, job=True)
rpc_tool("eink_list_user_files", "list_user_files", "Image files in a directory (default: Pictures).", RO,
         params={"directory": S}, args=lambda a: ((a.get("directory", ""),), {}))
rpc_tool("eink_list_custom_assets", "list_custom_assets", "Custom image library.", RO)
rpc_tool("eink_assets_import", "import_custom_asset", "Import an image into the custom library.", W,
         params={"source_path": S}, required=("source_path",), args=lambda a: ((a["source_path"],), {}))
rpc_tool("eink_assets_delete", "delete_custom_asset", "Delete a custom library image.", D, params={"path": S},
         required=("path",), args=lambda a: ((a["path"],), {}))
rpc_tool("eink_assets_select", "set_custom_selected_path", "Select a custom image.", WI, params={"path": S},
         required=("path",), args=lambda a: ((a["path"],), {}))
rpc_tool("eink_assets_slideshow", "set_custom_slideshow_enabled", "Custom slideshow on/off.", WI, params={"enabled": B},
         required=("enabled",), job=True, args=lambda a: ((bool(a["enabled"]),), {}))
rpc_tool("eink_send_custom_file", "send_custom_file", "Show an image file as the custom screen.", W,
         params={"path": S, "title": S}, required=("path",), job=True, args=lambda a: ((a["path"], a.get("title", "")), {}))
rpc_tool("eink_send_next_custom_file", "send_next_custom_file", "Show the next custom image.", W, job=True)


@tool("eink_photo_interval", "Photo-frame interval on/off and minutes (1-60).", WI, [("save_settings", "alias")],
      params={"enabled": B, "minutes": I}, required=("enabled",), job=True)
def _photo_interval(ctx: Ctx, a: dict):
    values = {"photo_frame_interval_enabled": bool(a["enabled"])}
    if "minutes" in a:
        values["photo_frame_interval_minutes"] = int(a["minutes"])
    return ctx.job("save_settings", [values], {}, a.get("wait_sec", DEFAULT_WAIT))


# ---------------------------------------------------------------------------------------
# Module data and agent
# ---------------------------------------------------------------------------------------
rpc_tool("eink_get_module_data", "get_module_data", "Upstream module data P0-P7.", RO)
rpc_tool("eink_set_module_data", "set_module_data", "Set module data (P0..P7); in dashboard mode this sends a frame.", W,
         params={"module": S, "data": O}, required=("module", "data"), job=True, args=lambda a: ((a["module"], a["data"]), {}))
rpc_tool("eink_agent_set", "chaotic_agent_event", "Feed an agent event to the bridge (drives the badge).", W,
         params={"event": O}, required=("event",), args=lambda a: ((a["event"],), {}))
rpc_tool("eink_agent_set_raw", "set_agent_status", "Upstream agent status (stored; no screen takeover unless "
         "config agent.takeover=auto).", W, params={"event": O}, required=("event",), job=True,
         args=lambda a: ((a["event"],), {}))


@tool("eink_agent_get", "Agent status (upstream view + bridge sessions and badge).", RO,
      [("get_agent_status", "primary"), ("chaotic_agent_state", "primary")])
def _agent_get(ctx: Ctx, a: dict):
    return {"status": ctx.rpc("get_agent_status"), "bridge": ctx.rpc("chaotic_agent_state")}


@tool("eink_agent_clear", "Clear agent status, bridge sessions and the badge.", D, [("clear_agent_status", "primary")], job=True)
def _agent_clear(ctx: Ctx, a: dict):
    return ctx.job("clear_agent_status", [], {}, a.get("wait_sec", DEFAULT_WAIT))


# ---------------------------------------------------------------------------------------
# Hooks and upstream
# ---------------------------------------------------------------------------------------
@tool("eink_hooks_status", "Claude/Codex hook installation and Codex trust state.", RO, [("cli:hooks status", "primary")])
def _hooks_status(ctx: Ctx, a: dict):
    from .agentcfg import hooks_status
    seen = None
    try:
        seen = (ctx.client.rpc("chaotic_agent_state", timeout=3) or {}).get("events_seen", {}).get("codex")
    except (DaemonUnavailable, RpcError):
        pass
    return hooks_status(seen)


@tool("eink_hooks_install", "Install Chaotic hooks into Claude Code / Codex config (shared global files): get the user's "
      "approval first, then call with confirm=true.", D, [("cli:hooks install", "primary")],
      params={"claude": B, "codex": B, "use_async": B, "confirm": B, "dry_run": B})
def _hooks_install(ctx: Ctx, a: dict):
    from .agentcfg import ConfigEditError, hooks_install
    dry = bool(a.get("dry_run", False))
    if not dry and not a.get("confirm"):
        raise ToolError("hooks change the user's global agent config: ask the user first, then call with confirm=true")
    try:
        changes = hooks_install(claude=a.get("claude", True), codex=a.get("codex", True),
                                use_async=a.get("use_async", True), dry_run=dry, confirm_codex_schema=bool(a.get("confirm")))
    except ConfigEditError as error:
        raise ToolError(str(error)) from error
    return [c.as_dict() for c in changes]


@tool("eink_hooks_uninstall", "Remove only Chaotic's hook entries.", D, [("cli:hooks uninstall", "primary")],
      params={"claude": B, "codex": B, "dry_run": B})
def _hooks_uninstall(ctx: Ctx, a: dict):
    from .agentcfg import ConfigEditError, hooks_uninstall
    try:
        return [c.as_dict() for c in hooks_uninstall(claude=a.get("claude", True), codex=a.get("codex", True),
                                                     dry_run=bool(a.get("dry_run", False)))]
    except ConfigEditError as error:
        raise ToolError(str(error)) from error


@tool("eink_upstream_check", "Check JSAUX upstream (repo mirror + jsaux.com package) for a new version (local job, network).",
      _ow(D), [("cli:upstream check", "primary")], job=True)
def _upstream_check(ctx: Ctx, a: dict):
    return local_job(["upstream", "check"], a.get("wait_sec"))


@tool("eink_upstream_stage", "Verify + extract an official installer zip into a staging dir and write the review.", W,
      [("cli:upstream stage", "primary")], params={"zip_path": S}, required=("zip_path",), job=True)
def _upstream_stage(ctx: Ctx, a: dict):
    return local_job(["upstream", "stage", str(a["zip_path"])], a.get("wait_sec"))


@tool("eink_upstream_diff", "Review summary of the staged package (<=60 KB) and the full file's path.", RO,
      [("cli:upstream diff", "primary")], params={"staging_dir": S})
def _upstream_diff(ctx: Ctx, a: dict):
    from .tools import upstream_sync
    staging = Path(a["staging_dir"]) if a.get("staging_dir") else upstream_sync.last_staged()
    if not staging:
        raise ToolError("nothing staged; run eink_upstream_stage")
    path = upstream_sync.write_review(staging, Path(paths.REPO))
    return {"review_path": str(path), "review": path.read_text()[:RESPONSE_CAP]}


@tool("eink_upstream_adopt", "Adopt the staged upstream into the repo (contract-checked). Needs confirm=true.", D,
      [("cli:upstream adopt", "primary")], params={"staging_dir": S, "confirm": B})
def _upstream_adopt(ctx: Ctx, a: dict):
    from .tools import upstream_sync
    if not a.get("confirm"):
        raise ToolError("adoption rewrites the vendored upstream: ask the user, then call with confirm=true")
    staging = Path(a["staging_dir"]) if a.get("staging_dir") else upstream_sync.last_staged()
    if not staging:
        raise ToolError("nothing staged")
    try:
        return upstream_sync.adopt(staging, Path(paths.REPO))
    except upstream_sync.PackageError as error:
        raise ToolError(str(error)) from error


# ---------------------------------------------------------------------------------------
# Escape hatch
# ---------------------------------------------------------------------------------------
@tool("eink_rpc", "Call any whitelisted daemon RPC. Methods that can send a frame always run as a job.", _ow(D),
      [("chaotic_job_start", "alias")], params={"method": S, "args": A, "kwargs": O, "as_job": B},
      required=("method",), job=True)
def _rpc(ctx: Ctx, a: dict):
    method = a["method"]
    if a.get("as_job") or method in SEND_PATH_RPCS:
        return ctx.job(method, a.get("args") or [], a.get("kwargs") or {}, a.get("wait_sec", DEFAULT_WAIT))
    return ctx.rpc(method, *(a.get("args") or []), **(a.get("kwargs") or {}))


@tool("eink_list_rpc_methods", "The daemon's RPC whitelist (from chaotic_info is not enough: this lists names).", RO,
      [("cli:rpc", "alias")])
def _list_rpc(ctx: Ctx, a: dict):
    from .daemon import CHAOTIC_RPC, UPSTREAM_EXTRA_RPC
    return sorted(set(STOCK_RPCS) | UPSTREAM_EXTRA_RPC | CHAOTIC_RPC)


STOCK_RPCS = (
    "get_status", "get_control_state", "get_settings", "save_settings", "scan", "connect", "set_connection_enabled",
    "disconnect", "desktop_disconnect", "refresh_now", "send_module", "send_dashboard", "send_clock", "send_weather",
    "set_mode", "set_timeline_sec", "set_auto_refresh", "set_photo_frame_folder", "import_photo_frame_asset",
    "list_photo_frame_files", "exclude_photo_frame_file", "set_photo_frame_selected_file", "list_user_files",
    "list_custom_assets", "import_custom_asset", "delete_custom_asset", "set_custom_selected_path",
    "set_custom_slideshow_enabled", "send_custom_file", "send_next_custom_file", "get_ip_location",
    "get_display_options", "get_weather_location_options", "search_weather_locations", "get_module_data",
    "set_module_data", "get_agent_status", "set_agent_status", "clear_agent_status")
# Methods whose upstream implementation can reach _send_prepared_bytes (computed by the
# ast audit in contracts.send_path_methods; the coverage test keeps this list honest),
# plus the Chaotic methods that send frames.
SEND_PATH_RPCS = frozenset({
    "clear_agent_status", "connect", "desktop_disconnect", "disconnect", "exclude_photo_frame_file",
    "import_photo_frame_asset", "refresh_now", "save_settings", "send_clock", "send_custom_file", "send_dashboard",
    "send_deck_status", "send_image", "send_module", "send_next_custom_file", "send_next_photo_frame_file",
    "send_weather", "set_agent_status", "set_auto_refresh", "set_connection_enabled", "set_custom_slideshow_enabled",
    "set_mode", "set_module_data", "set_photo_frame_folder", "set_timeline_sec",
    "chaotic_push_image", "chaotic_push_text", "chaotic_show_screen", "chaotic_clear_screen", "chaotic_set_rotation",
    "chaotic_album_show",
})


def call(name: str, arguments: dict, ctx: Ctx | None = None) -> Result:
    if name not in TOOLS:
        raise ToolError(f"unknown tool {name}")
    ctx = ctx or Ctx()
    out = TOOLS[name].handler(ctx, dict(arguments or {}))
    return out if isinstance(out, Result) else Result(out)


def render_content(result: Result) -> list[dict]:
    text = result.data if isinstance(result.data, str) else json.dumps(result.data, indent=1, default=str, ensure_ascii=False)
    if len(text) > RESPONSE_CAP:
        text = text[:RESPONSE_CAP] + "\n… [truncated: use filters / offset / limit]"
    content = [{"type": "text", "text": text}]
    if result.image_png:
        content.append({"type": "image", "data": base64.b64encode(result.image_png).decode(), "mimeType": "image/png"})
    return content


# ---------------------------------------------------------------------------------------
# Photo albums (~/Pictures/Chaotic Albums; originals are never changed)
# ---------------------------------------------------------------------------------------
_AL = _d(S, "album name")
_PH = _d(S, "photo id (from eink_album_get)")
_ADJ = _d(O, "adjustments (manual values always win over auto): black 0-254, white 1-255, gamma 0.3-3, "
          "brightness/contrast -100..100, shadows 0-100, clarity 0-100 (local contrast), sharpen 0-100, "
          "dither atkinson|floyd|ordered|threshold, threshold 1-254, invert, fit cover|contain, "
          "pad blur|white|black (fills outside the photo when zoomed out), focus_x/focus_y 0-1 + zoom 0.5-4 "
          "(set all three for hand framing; <1 zooms out), rotate 0|90|180|270, trim_l/trim_t/trim_r/trim_b "
          "0-0.45 (cut edges off first, e.g. a screenshot's buttons)")
rpc_tool("eink_album_list", "chaotic_album_list", "Photo albums with photo counts, cover and settings.", RO)
rpc_tool("eink_album_get", "chaotic_album_get", "One album: settings and every photo (auto values, manual adjust, "
         "effective values, caption, hidden, reviewed).", RO, params={"album": _AL}, required=("album",),
         args=lambda a: ((a["album"],), {}))
rpc_tool("eink_album_create", "chaotic_album_create", "Create an empty album.", W, params={"name": S},
         required=("name",), args=lambda a: ((a["name"],), {}))
rpc_tool("eink_album_rename", "chaotic_album_rename", "Rename an album (its folder too).", W,
         params={"album": _AL, "new_name": S}, required=("album", "new_name"),
         args=lambda a: ((a["album"], a["new_name"]), {}))
rpc_tool("eink_album_delete", "chaotic_album_delete", "Move a whole album folder to the Trash (needs confirm=true).", D,
         params={"album": _AL, "confirm": B}, required=("album", "confirm"),
         args=lambda a: ((a["album"],), {"confirm": bool(a.get("confirm"))}))
rpc_tool("eink_album_settings", "chaotic_album_settings", "Album slideshow settings: interval_sec (60-86400), order "
         "sequence|shuffle, caption none|caption|date|album, cover (photo id).", WI,
         params={"album": _AL, "interval_sec": I, "order": _d(S, "sequence | shuffle", enum=["sequence", "shuffle"]),
                 "caption": _d(S, "none | caption | date | album", enum=["none", "caption", "date", "album"]),
                 "cover": S}, required=("album",),
         args=lambda a: ((a["album"], {k: a[k] for k in ("interval_sec", "order", "caption", "cover") if k in a}), {}))
rpc_tool("eink_album_add", "chaotic_album_add", "Copy local image files or whole folders into an album (created if "
         "missing); each photo is auto-tuned for E-Ink. Originals stay local and are never changed.", W,
         params={"album": _AL, "paths": {"type": "array", "items": S, "description": "files or folders"},
                 "captions": _d(O, "file name -> caption"), "auto": _d(B, "auto-tune (default true)"),
                 "source": _d(S, "where the photos came from, e.g. phone")}, required=("album", "paths"),
         args=lambda a: ((a["album"], list(a["paths"])), {"source": a.get("source", "local"),
                                                          "auto": bool(a.get("auto", True)),
                                                          "captions": a.get("captions")}))
rpc_tool("eink_album_adjust", "chaotic_album_photo", "Adjust one photo for E-Ink (merged over earlier manual values "
         "unless replace=true; clear drops manual keys, e.g. focus_x/focus_y/zoom = back to auto framing), set its "
         "caption, hide/unhide it, or record a review note.", W,
         params={"album": _AL, "photo": _PH, "adjust": _ADJ, "replace": B, "hidden": B, "caption": S,
                 "clear": {"type": "array", "items": S, "description": "manual keys to drop"},
                 "reviewed": _d(S, "short review note, e.g. 'claude ok'")}, required=("album", "photo"),
         args=lambda a: ((a["album"], a["photo"]), {k: a[k] for k in ("adjust", "replace", "hidden", "caption",
                                                                       "reviewed", "clear") if k in a}))
rpc_tool("eink_album_retune", "chaotic_album_retune", "Auto-tune one photo again from its original (manual values "
         "dropped unless keep_manual).", WI, params={"album": _AL, "photo": _PH, "keep_manual": B},
         required=("album", "photo"),
         args=lambda a: ((a["album"], a["photo"]), {"keep_manual": bool(a.get("keep_manual", False))}))
rpc_tool("eink_album_retune_all", "chaotic_album_retune_all", "Reprocess every photo of an album from its untouched "
         "original (after an auto-tune improvement); manual values kept unless keep_manual=false.", W,
         params={"album": _AL, "keep_manual": B, "only_outdated": B}, required=("album",),
         args=lambda a: ((a["album"],), {"keep_manual": bool(a.get("keep_manual", True)),
                                         "only_outdated": bool(a.get("only_outdated", False))}))
rpc_tool("eink_album_remove_photo", "chaotic_album_remove_photo", "Take a photo out of an album; delete_file=true "
         "also moves its file to the Trash.", D, params={"album": _AL, "photo": _PH, "delete_file": B},
         required=("album", "photo"),
         args=lambda a: ((a["album"], a["photo"]), {"delete_file": bool(a.get("delete_file", False))}))
rpc_tool("eink_album_reorder", "chaotic_album_reorder", "Set the slideshow order (photo ids; missing ones keep their "
         "place at the end).", WI, params={"album": _AL, "ids": {"type": "array", "items": S}},
         required=("album", "ids"), args=lambda a: ((a["album"], list(a["ids"])), {}))
rpc_tool("eink_album_show", "chaotic_album_show", "Start the album slideshow on the E-Ink.", W,
         params={"album": _AL}, required=("album",), job=True, args=lambda a: ((a["album"],), {}))

rpc_tool("eink_album_show_pixel", "chaotic_album_show_pixel", "Start the same album on the Chaotic Pixel (colour, "
         "crossfade between photos); needs Chaotic Pixel running.", W, params={"album": _AL}, required=("album",),
         args=lambda a: ((a["album"],), {}))


@tool("eink_album_preview", "The exact E-Ink frame for one album photo (optionally with trial adjustments, not "
      "saved); returns the PNG. Nothing is sent to the panel.", RO, [("chaotic_album_preview", "primary")],
      params={"album": _AL, "photo": _PH, "adjust": _ADJ}, required=("album", "photo"))
def _album_preview(ctx: Ctx, a: dict):
    return _image_result(ctx, ctx.rpc("chaotic_album_preview", a["album"], a["photo"], a.get("adjust") or {},
                                      timeout=120))


# ---------------------------------------------------------------------------------------
# Coverage bookkeeping (checked by tests/test_mcp.py)
# ---------------------------------------------------------------------------------------
EXCLUDED_CORE_METHODS: dict[str, str] = {}
# Every CLI subcommand (and behaviour-changing flag) -> the tool that covers it, or a reason.
CLI_COVERAGE: dict[str, str] = {
    "status": "eink_status", "health": "eink_health", "info": "eink_info", "version": "eink_version",
    "logs": "eink_logs", "logs --follow": "EXCLUDED: unbounded stream; use eink_logs + eink_events",
    "events": "eink_events", "doctor": "eink_doctor", "doctor --fix": "eink_doctor.fix",
    "doctor --retire-stock": "eink_doctor.retire_stock", "doctor --icons": "eink_doctor.retire_icons",
    "doctor --prefetch-next-abi": "eink_doctor.prefetch_next_abi",
    "doctor --prefetch-private-python": "eink_doctor.prefetch_private_python",
    "maint": "EXCLUDED: = eink_upstream_check + eink_doctor prefetch flags",
    "handoff": "eink_handoff", "handoff --reimport-settings": "eink_handoff.reimport_settings",
    "decky-preflight": "eink_decky_preflight", "decky-preflight --backup": "eink_stock_settings_backup",
    "scan": "eink_scan", "connect": "eink_connect", "disconnect": "eink_disconnect",
    "desktop-disconnect": "eink_desktop_disconnect", "power": "eink_set_power", "show": "eink_show",
    "refresh": "eink_refresh", "push": "eink_push_image", "push --no-hold": "eink_push_image.hold",
    "push --no-dither": "eink_push_image.dither", "push --fit": "eink_push_image.fit",
    "preview": "eink_preview", "last-frame": "eink_last_frame",
    "settings": "EXCLUDED: covered by eink_get_settings / eink_save_settings",
    "display-options": "eink_get_display_options", "game-time-mode": "eink_set_game_time_mode",
    "rotation": "eink_set_rotation", "rotation --stock-order": "eink_set_rotation.items",
    "refresh-rate": "eink_set_refresh", "photo": "eink_photo_list", "assets": "eink_list_custom_assets",
    "weather": "eink_search_weather_locations", "screens": "eink_show_screen", "agent": "eink_agent_get",
    "hook": "EXCLUDED: stdin entry point for hook runners; agents use eink_agent_set",
    "hooks": "eink_hooks_status", "hooks --no-async": "eink_hooks_install.use_async",
    "hooks --dry-run": "eink_hooks_install.dry_run", "hooks --confirm-codex-schema": "eink_hooks_install.confirm",
    "register": "EXCLUDED: run it from a terminal; an MCP server must not rewrite its client's config",
    "unregister": "EXCLUDED: run it from a terminal; eink_mcp_status reports",
    "register --codex-cli": "EXCLUDED: register is terminal-only (see register)",
    "unregister --codex-cli": "EXCLUDED: unregister is terminal-only (see unregister)",
    "register --dry-run": "EXCLUDED: register is terminal-only (see register)",
    "unregister --dry-run": "EXCLUDED: unregister is terminal-only (see unregister)",
    "mcp --dry-run": "EXCLUDED: only for the register/unregister aliases",
    "mcp": "eink_mcp_status", "job": "eink_job_status",
    "config": "EXCLUDED: covered by eink_get_config / eink_set_config", "rpc": "eink_rpc",
    "upstream": "eink_upstream_check", "steam-shortcut": "eink_steam_shortcut",
    "steam-shortcut --dry-run": "eink_steam_shortcut.dry_run", "steam-shortcut --vdf": "EXCLUDED: test-only scratch path",
    "service": "eink_service",
    "album": "eink_album_list", "album --confirm": "eink_album_delete.confirm",
}
