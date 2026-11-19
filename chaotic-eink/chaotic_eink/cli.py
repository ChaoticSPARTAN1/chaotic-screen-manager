# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""``chaotic-eink`` command line.  Stdlib only; talks to the daemon over loopback HTTP.

Exit codes: 0 success, 1 RPC/command failure, 2 daemon unreachable.  ``--json`` (before
the subcommand) prints machine-readable output for every command.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__, paths
from .client import Client, DaemonUnavailable, RpcError

SHOW = {"dashboard": ("send_dashboard", []), "clock": ("send_clock", []), "weather": ("send_weather", [0, 0]),
        "performance": ("send_module", [2]), "calendar": ("send_module", [5]), "game": ("send_module", [1]),
        "photo": ("send_module", [6]), "agent": ("send_module", [7])}
SEND_TIMEOUT = 200


class CliError(RuntimeError):
    pass


def _kv(pairs: list[str]) -> dict:
    from .config import coerce_value
    out = {}
    for pair in pairs:
        if "=" not in pair:
            raise CliError(f"expected KEY=VALUE, got {pair!r}")
        key, value = pair.split("=", 1)
        out[key.strip()] = coerce_value(value)
    return out


def _emit(args, data: Any) -> None:
    if isinstance(data, str) and not args.json:
        print(data)
    else:
        print(json.dumps(data, indent=None if args.json else 1, default=str, ensure_ascii=False))


def _client(args) -> Client:
    return Client(timeout=SEND_TIMEOUT)


def _rpc(args, method: str, *a, **kw):
    return _client(args).rpc(method, *a, timeout=SEND_TIMEOUT, **kw)


def _job_reporter(args, argv: list[str]):
    from .localjobs import JobReporter
    return JobReporter(getattr(args, "job_id", None), argv)


# -- handlers --------------------------------------------------------------------------

def cmd_status(args):
    status = _rpc(args, "get_status")
    health = _client(args).health()
    if args.json:
        return {"status": status, "health": health}
    lines = [f"owner: {health.get('owner')}  dry_run: {health.get('dry_run')}  standby: {health.get('standby')}",
             f"connected: {status.get('connected')} ({status.get('connection_state')})  device: "
             f"{status.get('device_name') or status.get('device_address') or '-'}  battery: {status.get('battery', '-')}",
             f"badge: {(health.get('badge') or {}).get('state') or '-'}"]
    for item in (health.get("health") or {}).get("attention", []):
        lines.append(f"ATTENTION {item.get('code')}: {item.get('message')}")
    return "\n".join(lines)


def cmd_health(args):
    from . import health
    out = {"health_file": health.read()}
    try:
        out["daemon"] = _client(args).health()
    except DaemonUnavailable as error:
        out["daemon"] = {"reachable": False, "error": str(error)}
    return out


def cmd_info(args):
    return _rpc(args, "chaotic_info")


def cmd_version(args):
    try:
        installed = (paths.app_dir() / "VERSION").read_text().strip()
    except OSError:
        installed = None
    return {"package": __version__, "installed": installed}


def cmd_logs(args):
    argv = ["journalctl", "--user", "-u", paths.SERVICE_UNIT, "-n", str(args.lines), "--no-pager"]
    if args.follow:
        argv.append("-f")
        return subprocess.call(argv)
    return subprocess.run(argv, capture_output=True, text=True).stdout


def cmd_events(args):
    return _rpc(args, "chaotic_events", args.since, args.wait, args.limit)


def cmd_doctor(args):
    from . import doctor, runtime
    argv = ["doctor"] + [flag for flag, on in (("--fix", args.fix), ("--retire-stock", args.retire_stock),
                                               ("--icons", args.icons), ("--prefetch-next-abi", args.prefetch_next_abi),
                                               ("--prefetch-private-python", args.prefetch_private_python)) if on]
    with _job_reporter(args, argv) as job:
        result: dict = {}
        if args.prefetch_next_abi:
            job.progress("next-ABI prefetch")
            result["next_abi"] = runtime.prefetch_next_abi()
            result["rehearsal"] = runtime.degraded_rehearsal()
        if args.prefetch_private_python:
            job.progress("private Python")
            result["private_python"] = str(runtime.private_interpreter() or runtime.fetch_private_python())
        job.progress("checks")
        report = doctor.run_checks(fix=args.fix, retire_stock_flag=args.retire_stock, icons=args.icons)
        result["report"] = report
        job.finish({"ok": report["ok"], "summary": report["summary"], **{k: v for k, v in result.items() if k != "report"}})
    if args.json:
        return result
    text = doctor.format_report(report)
    extra = {k: v for k, v in result.items() if k != "report"}
    return text + ("\n" + json.dumps(extra, indent=1, default=str) if extra else "")


def cmd_maint(args):
    from .doctor import maint
    with _job_reporter(args, ["maint"]) as job:
        result = maint(progress=job.progress)
        job.finish(result)
    return result


def cmd_handoff(args):
    from . import handoff
    if args.action == "status":
        return handoff.status()
    argv = ["handoff", args.action] + (["--reimport-settings"] if getattr(args, "reimport_settings", False) else [])
    with _job_reporter(args, argv) as job:
        progress = lambda m: (job.progress(m), print(m, file=sys.stderr))  # noqa: E731
        try:
            result = (handoff.handoff_chaotic(reimport_settings=args.reimport_settings, progress=progress)
                      if args.action == "chaotic" else handoff.handoff_stock(progress=progress))
        except handoff.HandoffError as error:
            job.finish(None, str(error))
            raise CliError(str(error)) from error
        job.finish(result)
    return result


def cmd_preflight(args):
    from . import handoff
    if args.backup:
        return handoff.stock_settings_backup()
    return handoff.decky_preflight()


def cmd_scan(args):
    return _rpc(args, "scan")


def cmd_connect(args):
    address = args.address
    if not address:
        address = (_rpc(args, "get_settings") or {}).get("device_address")
        if not address:
            raise CliError("no saved panel address; run `chaotic-eink scan` first")
    return _rpc(args, "connect", address)


def cmd_simple(method: str, *fixed):
    return lambda args: _rpc(args, method, *fixed)


def cmd_power(args):
    return _rpc(args, "set_connection_enabled", args.state == "on")


def cmd_show(args):
    if args.target == "module":
        if args.module_id is None:
            raise CliError("show module needs N")
        return _rpc(args, "send_module", args.module_id)
    method, extra = SHOW[args.target]
    return _rpc(args, method, *extra)


def cmd_push(args):
    if args.kind == "image":
        return _rpc(args, "chaotic_push_image", path=str(Path(args.value).expanduser().resolve()), fit=args.fit,
                    dither=not args.no_dither, hold=not args.no_hold)
    return _rpc(args, "chaotic_push_text", args.title or "", args.body or "", hold=not args.no_hold)


def _save_png(args, info: dict) -> dict:
    if args.output and info.get("path"):
        Path(args.output).write_bytes(Path(info["path"]).read_bytes())
        info["saved_to"] = args.output
    return info


def cmd_preview(args):
    options = _kv(args.options or [])
    # the daemon writes only into its own preview folder; the CLI copies the file (security)
    return _save_png(args, _rpc(args, "chaotic_preview", args.target, options))


def cmd_last_frame(args):
    return _save_png(args, _rpc(args, "chaotic_last_frame"))


def cmd_settings(args):
    if args.action == "get":
        settings = _rpc(args, "get_settings")
        return settings.get(args.key) if args.key else settings
    return _rpc(args, "save_settings", _kv(args.pairs))


def cmd_display_options(args):
    from .mcp_tools import filter_display_options
    raw = _rpc(args, "get_display_options")
    return filter_display_options(raw, {"section": args.section or "", "query": args.query or "",
                                        "offset": args.offset, "limit": args.limit})


def cmd_game_time_mode(args):
    return _rpc(args, "save_settings", {"game_time_display_mode": args.mode})


def cmd_rotation(args):
    if args.action == "show":
        return _rpc(args, "chaotic_get_rotation")
    items = None
    if args.stock_order:
        items = [f"module:{m}" for m in (0, 4, 3, 1, 2, 5)]
    elif args.items:
        items = [i.strip() for i in args.items.split(",") if i.strip()]
    return _rpc(args, "chaotic_set_rotation", args.action == "on", args.minutes, items)


def cmd_refresh_rate(args):
    if args.action == "show":
        return _rpc(args, "chaotic_get_refresh")
    kwargs = {}
    if args.action in ("scheduled", "fast"):
        kwargs["mode"] = args.action
    if args.interval is not None:
        kwargs["live_interval_sec"] = args.interval
    if args.in_game is not None:
        kwargs["in_game_interval_sec"] = args.in_game
    if args.min_gap is not None:
        kwargs["fast_min_gap_sec"] = args.min_gap
    return _rpc(args, "chaotic_set_refresh", **kwargs)


def cmd_photo(args):
    action = args.action
    if action == "folder":
        return _rpc(args, "set_photo_frame_folder", str(Path(args.value).expanduser()))
    if action == "list":
        return _rpc(args, "list_photo_frame_files")
    if action == "exclude":
        return _rpc(args, "exclude_photo_frame_file", args.value)
    if action == "select":
        return _rpc(args, "set_photo_frame_selected_file", args.value)
    if action == "next":
        return _rpc(args, "send_next_photo_frame_file")
    values = {"photo_frame_interval_enabled": args.value == "on"}
    if args.minutes:
        values["photo_frame_interval_minutes"] = args.minutes
    return _rpc(args, "save_settings", values)


def cmd_album(args):
    action, name, rest = args.action, args.name, args.rest
    if action == "list":
        return _rpc(args, "chaotic_album_list")
    if not name:
        raise SystemExit(f"album {action}: name the album")
    if action == "get":
        return _rpc(args, "chaotic_album_get", name)
    if action == "create":
        return _rpc(args, "chaotic_album_create", name)
    if action == "add":
        return _rpc(args, "chaotic_album_add", name, [str(Path(p).expanduser().resolve()) for p in rest])
    if action == "show":
        return _rpc(args, "chaotic_album_show", name)
    return _rpc(args, "chaotic_album_delete", name, confirm=bool(args.confirm))


def cmd_assets(args):
    action = args.action
    if action == "list":
        return _rpc(args, "list_custom_assets")
    if action == "files":
        return _rpc(args, "list_user_files", args.value or "")
    method = {"import": "import_custom_asset", "delete": "delete_custom_asset", "select": "send_custom_file"}[action]
    return _rpc(args, method, str(Path(args.value).expanduser()) if action != "delete" else args.value)


def cmd_weather(args):
    action = args.action
    if action == "search":
        return _rpc(args, "search_weather_locations", " ".join(args.rest))
    if action == "set-city":
        query = " ".join(args.rest)
        matches = _rpc(args, "search_weather_locations", query)
        if not matches:
            raise CliError(f"no city matches {query!r}")
        return _rpc(args, "save_settings", {"weather_location_mode": "manual", "weather_manual_location": matches[0]})
    if action == "auto":
        return _rpc(args, "save_settings", {"weather_location_mode": "auto"})
    if action == "unit":
        unit = {"c": "celsius", "f": "fahrenheit"}.get((args.rest or ["c"])[0].lower())
        if not unit:
            raise CliError("unit must be c or f")
        return _rpc(args, "save_settings", {"weather_temperature_unit": unit})
    return _rpc(args, "get_ip_location")


def cmd_screens(args):
    if args.action == "list":
        return _rpc(args, "chaotic_list_screens")
    if args.action == "clear":
        return _rpc(args, "chaotic_clear_screen")
    return _rpc(args, "chaotic_show_screen", args.screen_id, _kv(args.options or []))


def cmd_agent(args):
    if args.action == "status":
        return {"status": _rpc(args, "get_agent_status"), "bridge": _rpc(args, "chaotic_agent_state")}
    if args.action == "set":
        return _rpc(args, "chaotic_agent_event", _kv(args.pairs))
    if args.action == "clear":
        return _rpc(args, "clear_agent_status")
    from .config import dotted_to_nested
    return _rpc(args, "chaotic_set_config", {"agent": _kv(args.pairs)}) if args.pairs else _rpc(args, "chaotic_get_config")["agent"]


def cmd_hook(args):
    from .hooks.agent_hook import main as hook_main
    return hook_main([args.provider])


def _changes(changes) -> list:
    return [c.as_dict() for c in changes]


def cmd_hooks(args):
    from . import agentcfg
    both = not args.claude and not args.codex
    claude, codex = args.claude or both, args.codex or both
    if args.action == "status":
        seen = None
        try:
            seen = (Client(timeout=3).rpc("chaotic_agent_state") or {}).get("events_seen", {}).get("codex")
        except (DaemonUnavailable, RpcError):
            pass
        return agentcfg.hooks_status(seen)
    if args.action == "install":
        return _changes(agentcfg.hooks_install(claude=claude, codex=codex, use_async=not args.no_async,
                                               dry_run=args.dry_run, confirm_codex_schema=args.confirm_codex_schema))
    return _changes(agentcfg.hooks_uninstall(claude=claude, codex=codex, dry_run=args.dry_run))


def cmd_register(args):
    from . import agentcfg
    both = not args.claude and not args.codex
    changes = []
    if args.action == "register":
        if args.claude or both:
            changes += agentcfg.register_claude(level=args.permissions, dry_run=args.dry_run)
        if args.codex or both:
            changes += agentcfg.register_codex(level=args.permissions, dry_run=args.dry_run, codex_bin=args.codex_bin,
                                               use_cli=getattr(args, "codex_cli", False))
    else:
        if args.claude or both:
            changes += agentcfg.unregister_claude(dry_run=args.dry_run)
        if args.codex or both:
            changes += agentcfg.unregister_codex(dry_run=args.dry_run)
    return _changes(changes)


def cmd_mcp(args):
    from . import agentcfg
    if args.action == "status":
        return agentcfg.mcp_status()
    if args.action == "tools":
        from .mcp_tools import TOOLS
        return sorted(TOOLS)
    args.action = args.action  # register/unregister aliases
    return cmd_register(args)


def cmd_job(args):
    from . import localjobs
    try:
        return Client(timeout=60).rpc("chaotic_job_status", args.job_id, 45 if args.action == "wait" else 0, timeout=60)
    except (DaemonUnavailable, RpcError):
        return localjobs.wait(args.job_id, 45) if args.action == "wait" else localjobs.status(args.job_id)


def cmd_config(args):
    if args.action == "get":
        return _rpc(args, "chaotic_get_config")
    from .config import dotted_to_nested
    return _rpc(args, "chaotic_set_config", dotted_to_nested(_kv(args.pairs)))


def cmd_rpc(args):
    a = json.loads(args.args) if args.args else []
    kw = json.loads(args.kwargs) if args.kwargs else {}
    return _rpc(args, args.method, *a, **kw)


def cmd_upstream(args):
    from .tools import upstream_sync
    repo = Path(paths.REPO)
    if args.action == "check":
        with _job_reporter(args, ["upstream", "check"]) as job:
            result = upstream_sync.check()
            job.finish(result)
        return result
    if args.action == "stage":
        with _job_reporter(args, ["upstream", "stage"]) as job:
            staging = upstream_sync.stage(Path(args.zip))
            review = upstream_sync.write_review(staging, repo)
            result = {"staging_dir": str(staging), "review_path": str(review)}
            job.finish(result)
        return result
    staging = Path(args.staging) if args.staging else upstream_sync.last_staged()
    if not staging:
        raise CliError("nothing staged; run `chaotic-eink upstream stage ZIP`")
    if args.action == "diff":
        return upstream_sync.review(staging, repo)
    return upstream_sync.adopt(staging, repo)


def cmd_steam_shortcut(args):
    from .tools import add_steam_shortcut
    argv = [args.action] + (["--dry-run"] if args.dry_run else []) + (["--vdf", args.vdf] if args.vdf else [])
    with _job_reporter(args, ["steam-shortcut", args.action]) as job:
        code = add_steam_shortcut.main(argv)
        job.finish({"exit": code})
    return None


def cmd_service(args):
    from . import sysd
    from .handoff import systemctl, unit_show
    if args.action == "status":
        return unit_show(paths.SERVICE_UNIT, "ActiveState", "SubState", "MainPID", "UnitFileState")
    try:
        proc = systemctl(args.action, paths.SERVICE_UNIT)
    except sysd.RealSystemdRefused as error:
        raise CliError(str(error)) from error
    return {"returncode": proc.returncode, "stderr": proc.stderr.strip()}


# -- parser ----------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chaotic-eink", description="Chaotic E-Ink: control the JSAUX E-Ink faceplate")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--allow-real-systemd", action="store_true",
                        help="let a scratch-prefix / dry-run invocation change real user units (default: refused)")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, handler, help_text, **kw):
        p = sub.add_parser(name, help=help_text, **kw)
        p.set_defaults(handler=handler)
        return p

    def job_id(p):
        p.add_argument("--job-id", help=argparse.SUPPRESS)

    add("status", cmd_status, "panel + daemon status")
    add("health", cmd_health, "health.json attention items")
    add("info", cmd_info, "versions, runtime, owner, refresh policy")
    add("version", cmd_version, "installed version")
    p = add("logs", cmd_logs, "daemon journal")
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("-n", "--lines", type=int, default=80)
    p = add("events", cmd_events, "daemon events (long-poll)")
    p.add_argument("--since", type=int, default=0)
    p.add_argument("--wait", type=float, default=0)
    p.add_argument("--limit", type=int, default=200)
    p = add("doctor", cmd_doctor, "health checks (+ safe fixes)")
    for flag in ("--fix", "--retire-stock", "--icons", "--prefetch-next-abi", "--prefetch-private-python"):
        p.add_argument(flag, action="store_true")
    job_id(p)
    p = add("maint", cmd_maint, "weekly maintenance (what the timer runs)")
    job_id(p)
    p = add("handoff", cmd_handoff, "panel ownership: status | chaotic | stock")
    p.add_argument("action", choices=("status", "chaotic", "stock"))
    p.add_argument("--reimport-settings", action="store_true")
    job_id(p)
    p = add("decky-preflight", cmd_preflight, "read-only Decky-removal readiness (writes nothing)")
    p.add_argument("--backup", action="store_true", help="copy the stock settings into our config dir")
    add("scan", cmd_scan, "scan for panels")
    p = add("connect", cmd_connect, "connect (default: saved address)")
    p.add_argument("address", nargs="?")
    add("disconnect", cmd_simple("disconnect"), "disconnect")
    add("desktop-disconnect", cmd_simple("desktop_disconnect"), "release a desktop-app session")
    p = add("power", cmd_power, "panel connection on/off")
    p.add_argument("state", choices=("on", "off"))
    p = add("show", cmd_show, "show a stock screen")
    p.add_argument("target", choices=(*SHOW, "module"))
    p.add_argument("module_id", nargs="?", type=int)
    add("refresh", cmd_simple("refresh_now"), "re-send the current screen")
    p = add("push", cmd_push, "push an image or text")
    p.add_argument("kind", choices=("image", "text"))
    p.add_argument("value", nargs="?", help="image path")
    p.add_argument("--fit", default="contain", choices=("contain", "cover", "stretch"))
    p.add_argument("--no-dither", action="store_true")
    p.add_argument("--no-hold", action="store_true")
    p.add_argument("--title")
    p.add_argument("--body")
    p = add("preview", cmd_preview, "render without touching the panel")
    p.add_argument("target")
    p.add_argument("options", nargs="*", help="k=v options (text/screen targets)")
    p.add_argument("-o", "--output")
    p = add("last-frame", cmd_last_frame, "last frame sent")
    p.add_argument("-o", "--output")
    p = add("settings", cmd_settings, "upstream settings")
    p.add_argument("action", choices=("get", "set"))
    p.add_argument("key", nargs="?")
    p.add_argument("pairs", nargs="*")
    p = add("display-options", cmd_display_options, "timezones / weather catalog, filtered")
    p.add_argument("--section", choices=("zones", "weather_locations"))
    p.add_argument("--query")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=50)
    p = add("game-time-mode", cmd_game_time_mode, "Game Time mode")
    p.add_argument("mode", choices=("time", "poster", "auto"))
    p = add("rotation", cmd_rotation, "module rotation")
    p.add_argument("action", choices=("show", "on", "off"))
    p.add_argument("--minutes", type=int, default=5)
    p.add_argument("--items")
    p.add_argument("--stock-order", action="store_true")
    p = add("refresh-rate", cmd_refresh_rate, "how often the panel refreshes (scheduled|fast)")
    p.add_argument("action", choices=("show", "scheduled", "fast", "set"))
    p.add_argument("--interval", type=int, help="live screens, seconds (10-3600; stock 60)")
    p.add_argument("--in-game", type=int, help="while a game runs, seconds")
    p.add_argument("--min-gap", type=int, help="fast mode: seconds between frames")
    p = add("photo", cmd_photo, "photo frame")
    p.add_argument("action", choices=("folder", "list", "exclude", "select", "next", "interval"))
    p.add_argument("value", nargs="?")
    p.add_argument("--minutes", type=int)
    p = add("album", cmd_album, "photo albums (~/Pictures/Chaotic Albums)")
    p.add_argument("action", choices=("list", "get", "create", "add", "show", "delete"))
    p.add_argument("name", nargs="?")
    p.add_argument("rest", nargs="*", help="add: photo files or folders")
    p.add_argument("--confirm", action="store_true", help="delete: really move the album to the Trash")
    p = add("assets", cmd_assets, "custom image library")
    p.add_argument("action", choices=("list", "files", "import", "delete", "select"))
    p.add_argument("value", nargs="?")
    p = add("weather", cmd_weather, "weather location and units")
    p.add_argument("action", choices=("search", "set-city", "auto", "unit", "ip-location"))
    p.add_argument("rest", nargs="*")
    p = add("screens", cmd_screens, "Chaotic screens")
    p.add_argument("action", choices=("list", "show", "clear"))
    p.add_argument("screen_id", nargs="?")
    p.add_argument("options", nargs="*")
    p = add("agent", cmd_agent, "agent status / badge")
    p.add_argument("action", choices=("status", "set", "clear", "config"))
    p.add_argument("pairs", nargs="*")
    p = add("hook", cmd_hook, "hook entry (reads JSON on stdin, always exits 0)")
    p.add_argument("provider", choices=("claude", "codex"))
    p = add("hooks", cmd_hooks, "install/uninstall/status of agent hooks (shared files!)")
    p.add_argument("action", choices=("install", "uninstall", "status"))
    p.add_argument("--claude", action="store_true")
    p.add_argument("--codex", action="store_true")
    p.add_argument("--no-async", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--confirm-codex-schema", action="store_true")
    for name in ("register", "unregister"):
        p = add(name, cmd_register, f"{name} the MCP server with Claude Code / Codex (shared files!)")
        p.set_defaults(action=name)
        p.add_argument("--claude", action="store_true")
        p.add_argument("--codex", action="store_true")
        p.add_argument("--permissions", choices=("full", "prompt_destructive", "none"), default="prompt_destructive")
        p.add_argument("--codex-bin")
        p.add_argument("--codex-cli", action="store_true", help="use `codex mcp add` (re-serializes config.toml)")
        p.add_argument("--dry-run", action="store_true")
    p = add("mcp", cmd_mcp, "MCP registration status, tool list (register/unregister aliases)")
    p.add_argument("action", choices=("status", "tools", "register", "unregister"))
    p.add_argument("--claude", action="store_true")
    p.add_argument("--codex", action="store_true")
    p.add_argument("--permissions", choices=("full", "prompt_destructive", "none"), default="prompt_destructive")
    p.add_argument("--codex-bin")
    p.add_argument("--dry-run", action="store_true")
    p = add("job", cmd_job, "job status")
    p.add_argument("action", choices=("status", "wait"))
    p.add_argument("job_id")
    p = add("config", cmd_config, "Chaotic config (k.sub=v)")
    p.add_argument("action", choices=("get", "set"))
    p.add_argument("pairs", nargs="*")
    p = add("rpc", cmd_rpc, "raw RPC")
    p.add_argument("method")
    p.add_argument("args", nargs="?")
    p.add_argument("kwargs", nargs="?")
    p = add("upstream", cmd_upstream, "upstream tracking")
    p.add_argument("action", choices=("check", "stage", "diff", "adopt"))
    p.add_argument("zip", nargs="?")
    p.add_argument("--staging")
    job_id(p)
    p = add("steam-shortcut", cmd_steam_shortcut, "Steam shortcut for the Chaotic menu (real run stops Steam)")
    p.add_argument("action", choices=("install", "status", "uninstall"))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--vdf")
    job_id(p)
    p = add("service", cmd_service, "start/stop/restart/status of the daemon unit")
    p.add_argument("action", choices=("start", "stop", "restart", "status"))
    return parser


def main(argv: list[str] | None = None) -> int:
    paths.repair_session_env()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.allow_real_systemd:
        from . import sysd
        os.environ[sysd.ALLOW_ENV] = "1"
    if args.command == "hook":
        return cmd_hook(args)
    try:
        result = args.handler(args)
    except DaemonUnavailable as error:
        print(f"chaotic-eink: {error} (is it running? `chaotic-eink doctor`)", file=sys.stderr)
        return 2
    except (RpcError, CliError) as error:
        print(f"chaotic-eink: {error}", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 -- surface every failure as exit 1 with a message
        name = type(error).__name__
        print(f"chaotic-eink: {name}: {error}", file=sys.stderr)
        return 1
    if isinstance(result, int) and not isinstance(result, bool) and args.command == "logs":
        return result
    if result is not None:
        _emit(args, result)
    if args.command in ("doctor",) and isinstance(result, (str, dict)):
        ok = (result.get("report", {}) if isinstance(result, dict) else {}).get("ok", True)
        return 0 if ok or not args.json else 1
    if result is False:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
