# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Static contract between the Chaotic overlay and the vendored upstream tree.

Everything here works on source text with ``ast``; nothing from the checked tree is
imported or executed, so the same checks run safely against a freshly staged package
before adoption (``chaotic-eink upstream adopt``) and against ``upstream/`` in tests.
"""
from __future__ import annotations

import ast
from pathlib import Path

# EInkCore members the overlay calls, overrides or reads.
CORE_MEMBERS = (
    "_main", "_unload", "_send_prepared_bytes", "_render_bytes", "_ensure_rendering_ready",
    "_verify_candidate", "scan", "_run_foreground_display_request", "_capture_agent_restore_target",
    "_restore_agent_target", "_dispatch_module", "_get_active_display_target",
    "_refresh_active_display", "_do_refresh", "_scheduled_refresh_tick", "set_auto_refresh",
    "_sync_refresh_loop", "_should_run_module_switch_loop", "_should_run_photo_frame_loop",
    "_should_run_refresh_loop", "_cycle_loop", "_send_module_switch_target", "_refresh_codex_status",
    "_compose_monohub_data", "_compose_weather_data", "_compose_game_progress_data",
    "_compose_status_bar_data", "_compose_performance_data", "_compose_game_time_render_data",
    "_queue_scheduled_refresh", "_ensure_reconnect_task", "_set_connection_state",
    "_connection_enabled", "_emit_status", "_build_status", "_agent_display_payload",
    "_scan_bluetoothctl_devices", "_rediscover_ble_client_target", "_get_ble_client_target",
    "_try_system_connect", "_recover_bluez_discovery", "_run_bluetoothctl",
    "_read_bluetoothctl_info", "_refresh_display_battery_from_bluez_cache", "save_settings",
    "get_settings", "get_status", "send_clock", "send_dashboard", "send_custom_file", "set_mode",
)
CORE_ATTRIBUTES = ("_agent_takeover_active", "_agent_status", "_ble_lock", "_last_transfer",
                   "_device_connected", "_module_data")
MAIN_FUNCTIONS = (
    "_prepare", "_target_refresh_cadence", "_target_refresh_key", "_target_refresh_is_due",
    "_get_font", "_get_font_regular", "_get_agent_font", "_find_running_steam_game",
    "_process_session_minutes", "_steam_app_id_for_game_dir", "_parse_gameprocess_log",
    "_save_settings", "_load_settings", "_normalize_settings", "_read_display_refresh_rate",
    "_parse_active_refresh_rate", "get_deck_status", "render_p0_fullscreen", "render_p4_fullscreen",
    "render_module_fullscreen", "_render_bytes_locally", "_ensure_pillow", "_prefer_plugin_python_paths",
)
MAIN_NAMES = ("AGENT_MODULE_ID", "DISPLAY_MODE_SEQUENCE", "PHOTO_FRAME_IMAGE_EXTENSIONS",
              "SCREEN_W", "SCREEN_H", "FW_VERSION", "BleakClient", "BleakScanner",
              "get_global_bluez_manager", "normalize_agent_event", "FOREGROUND_BLE_WAIT_TIMEOUT_SEC",
              "MODULE_SWITCH_MODULE_IDS", "LIVE_DISPLAY_REFRESH_SEC", "plugin_dir", "py_modules_dir")
DAEMON_NAMES = ("create_app", "RPC_METHODS", "CONTROL_STATE_MUTATION_METHODS", "EVENT_HUB_KEY",
                "STATE_KEY", "publish_control_state", "get_control_state_snapshot", "SERVICE_NAME",
                "SERVICE_VERSION")
OTHER = {
    "daemon_client.py": ("DAEMON_SERVICE",),
    "desktop_app.py": ("APP_TITLE", "APP_ID", "WINDOW_ICON", "PRODUCT_NAME", "main"),
    "desktop_controller.py": ("RawGamepadInput", "RawPuckInput", "InputGate"),
    "desktop_i18n.py": ("translate", "resolve_language"),
    "agent_status.py": ("normalize_agent_event", "is_agent_active"),
    "eink_display.py": ("build_display_data_packet", "parse_response_frame", "DeviceInfo",
                        "CMD_QUERY_INFO", "CMD_SEND_DATA", "HEADER_RSP", "FOOTER_RSP", "NOTIFY_UUID",
                        "WRITE_UUID"),
}

# Names whose call or attribute use means "this function can reach BlueZ".
BLE_NAMES = ("BleakClient", "BleakScanner", "get_global_bluez_manager")
# Methods ChaoticCore overrides so that, in dry-run/standby, no BLE call can happen.
BLE_GUARDED_METHODS = frozenset({
    "_verify_candidate", "scan", "_scan_bluetoothctl_devices", "_rediscover_ble_client_target",
    "_get_ble_client_target", "_try_system_connect", "_recover_bluez_discovery", "_run_bluetoothctl",
    "_read_bluetoothctl_info", "_refresh_display_battery_from_bluez_cache", "_send_prepared_bytes",
    "_query_device_info", "_connect_saved_address_fast", "_connect_unlocked", "_scan_bleak_devices",
    "_verify_scan_results",
})


def _module_names(tree: ast.Module) -> set[str]:
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
    return names


def _class(tree: ast.Module, name: str) -> ast.ClassDef | None:
    return next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name), None)


def _class_members(cls: ast.ClassDef) -> set[str]:
    out = set()
    for node in cls.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.add(node.name)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
        elif isinstance(node, ast.Assign):
            out.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return out


def parse(path: Path) -> ast.Module:
    return ast.parse(Path(path).read_text(encoding="utf-8"), filename=str(path))


def check_upstream_tree(root: Path) -> list[str]:
    """Return a list of contract violations (empty = compatible)."""
    root = Path(root)
    problems: list[str] = []
    try:
        main = parse(root / "main.py")
        daemon = parse(root / "eink_daemon.py")
    except (OSError, SyntaxError) as error:
        return [f"cannot parse upstream: {error}"]
    names = _module_names(main)
    problems += [f"main.{n} missing" for n in MAIN_FUNCTIONS + MAIN_NAMES if n not in names]
    core = _class(main, "EInkCore")
    if core is None:
        problems.append("main.EInkCore missing")
    else:
        members = _class_members(core)
        problems += [f"EInkCore.{m} missing" for m in CORE_MEMBERS + CORE_ATTRIBUTES if m not in members]
    dnames = _module_names(daemon)
    problems += [f"eink_daemon.{n} missing" for n in DAEMON_NAMES if n not in dnames]
    for node in daemon.body:
        if isinstance(node, ast.FunctionDef) and node.name == "create_app":
            args = [a.arg for a in node.args.args]
            if args[:2] != ["core", "settings_dir"]:
                problems.append(f"eink_daemon.create_app signature changed: {args}")
    for rel, wanted in OTHER.items():
        try:
            tree_names = _module_names(parse(root / rel))
        except (OSError, SyntaxError) as error:
            problems.append(f"{rel}: {error}")
            continue
        problems += [f"{rel}: {n} missing" for n in wanted if n not in tree_names]
    if (root / "py_modules").exists() and root.name == "upstream":
        problems.append("upstream/py_modules must not exist")
    problems += ble_touchpoint_violations(main)
    problems += font_path_violations(main)
    return problems


def _functions_with_owner(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield None, node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield node.name, item


def ble_touchpoints(tree: ast.Module) -> dict[str, list[int]]:
    """Map ``Class.method`` -> line numbers of direct BLE calls (bleak names, or a
    subprocess argv whose first string element is ``bluetoothctl``)."""
    out: dict[str, list[int]] = {}
    for owner, func in _functions_with_owner(tree):
        label = f"{owner}.{func.name}" if owner else func.name
        for node in ast.walk(func):
            hit = False
            if isinstance(node, ast.Name) and node.id in BLE_NAMES and isinstance(node.ctx, ast.Load):
                hit = True
            elif isinstance(node, ast.Attribute) and node.attr in BLE_NAMES:
                hit = True
            elif isinstance(node, (ast.List, ast.Tuple)) and node.elts:
                first = node.elts[0]
                if isinstance(first, ast.Constant) and first.value == "bluetoothctl":
                    hit = True
            if hit:
                out.setdefault(label, []).append(node.lineno)
    return out


def ble_touchpoint_violations(tree: ast.Module) -> list[str]:
    problems = []
    for label, lines in sorted(ble_touchpoints(tree).items()):
        owner, _, name = label.rpartition(".")
        if owner == "EInkCore" and name in BLE_GUARDED_METHODS:
            continue
        problems.append(f"unguarded BLE touchpoint {label} (lines {lines})")
    return problems


def font_path_violations(tree: ast.Module) -> list[str]:
    allowed = {"_get_font", "_get_font_regular", "_get_agent_font"}
    problems = []
    for owner, func in _functions_with_owner(tree):
        if owner is None and func.name in allowed:
            continue
        for node in ast.walk(func):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "/usr/share/fonts" in node.value:
                problems.append(f"font path outside the patched getters: {func.name} line {node.lineno}")
    return problems


def send_path_methods(tree: ast.Module) -> set[str]:
    """EInkCore methods that can reach ``_send_prepared_bytes`` through ``self.`` calls."""
    core = _class(tree, "EInkCore")
    if core is None:
        return set()
    calls: dict[str, set[str]] = {}
    for item in core.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            callees = set()
            for node in ast.walk(item):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "self"):
                    callees.add(node.attr)
            calls[item.name] = callees
    reaching = {"_send_prepared_bytes"}
    changed = True
    while changed:
        changed = False
        for name, callees in calls.items():
            if name not in reaching and callees & reaching:
                reaching.add(name)
                changed = True
    return reaching


def public_core_coroutines(tree: ast.Module) -> set[str]:
    core = _class(tree, "EInkCore")
    return {n.name for n in core.body if isinstance(n, ast.AsyncFunctionDef) and not n.name.startswith("_")} if core else set()
