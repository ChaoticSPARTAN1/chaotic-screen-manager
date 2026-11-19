# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Bootstrap the vendored upstream modules inside a Chaotic process.

Upstream expects to be a Decky plugin: it imports a ``decky`` module and reads three
attributes from it (``DECKY_PLUGIN_SETTINGS_DIR``, ``logger``, ``emit``).  We provide a
stub, point upstream at our settings directory and apply the module-level patches.  No
upstream file is edited; every change is attribute rebinding on imported modules.
"""
from __future__ import annotations

import logging
import os
import sys
import types
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from . import paths

LOG = logging.getLogger("chaotic-eink.upstream")

_EMIT: Optional[Callable[[str, Any], Awaitable[None]]] = None


class _LoggerAdapter:
    def info(self, message: str, *args: Any) -> None:
        # Chaotic's fast refresh mode queues keys ("fast", …) every few seconds; upstream's
        # per-refresh "started" line would flood the journal, so it goes to DEBUG.
        if (message.startswith("Background refresh started") and args
                and isinstance(args[0], tuple) and args[0][:1] == ("fast",)):
            LOG.debug(message, *args)
            return
        LOG.info(message, *args)

    def warning(self, message: str, *args: Any) -> None:
        LOG.warning(message, *args)

    def error(self, message: str, *args: Any) -> None:
        LOG.error(message, *args)

    def debug(self, message: str, *args: Any) -> None:
        LOG.debug(message, *args)

    def exception(self, message: str, *args: Any) -> None:
        LOG.exception(message, *args)


async def _emit(event: str, payload: Any = None) -> None:
    if _EMIT is not None:
        await _EMIT(event, payload)


def set_emitter(fn: Optional[Callable[[str, Any], Awaitable[None]]]) -> None:
    """Route upstream ``decky.emit`` calls (resolved at call time) to ``fn``."""
    global _EMIT
    _EMIT = fn


def upstream_root() -> Path:
    override = os.environ.get("CHAOTIC_EINK_UPSTREAM_DIR", "").strip()
    return Path(override) if override else paths.upstream_dir()


def configure_env(settings_dir: Path, *, dry_run: bool) -> None:
    os.environ["JSAUX_EINK_SETTINGS_DIR"] = str(settings_dir)
    # Hard-set: upstream's LAN bind and agent-token paths stay dead in every Chaotic process.
    os.environ["JSAUX_AGENT_BRIDGE_ENABLED"] = "0"
    os.environ.pop("JSAUX_AGENT_TOKEN", None)
    os.environ["JSAUX_EINK_DESKTOP_LEASE"] = str(paths.desktop_lease())
    if dry_run:
        # A simulated panel must never hold the real shared BLE adapter lease (it would
        # delay the stock daemon's transfers) or write the shared foreground token.
        os.environ["JSAUX_SHARED_BLE_ADAPTER_LOCK"] = str(paths.state_dir() / "dry-run-ble-adapter.lock")
        os.environ["JSAUX_SHARED_BLE_FOREGROUND_PRIORITY"] = str(paths.state_dir() / "dry-run-ble-priority.json")
        os.environ["JSAUX_EINK_DESKTOP_LEASE"] = str(paths.state_dir() / "dry-run-desktop.lock")


def install_decky_stub(settings_dir: Path) -> types.ModuleType:
    module = sys.modules.get("decky")
    if module is None or not getattr(module, "__chaotic__", False):
        module = types.ModuleType("decky")
        module.__chaotic__ = True  # type: ignore[attr-defined]
        sys.modules["decky"] = module
    module.DECKY_PLUGIN_SETTINGS_DIR = str(settings_dir)  # type: ignore[attr-defined]
    module.logger = _LoggerAdapter()  # type: ignore[attr-defined]
    module.emit = _emit  # type: ignore[attr-defined]
    return module


_FAKE_IP = {"ip": "203.0.113.7", "lat": 40.71, "lon": -74.0, "city": "Dry Run City",
            "country": "US", "timezone": "America/New_York"}


async def _fake_fetch_ip_location() -> dict:
    return dict(_FAKE_IP)


async def _fake_fetch_weather(lat: float, lon: float):
    return {
        "timezone": "America/New_York",
        "current": {"temperature_2m": 18.5, "weather_code": 2, "relative_humidity_2m": 55,
                    "wind_speed_10m": 9.0},
        "daily": {"time": ["2026-11-14", "2026-11-15", "2026-11-16", "2026-11-17"],
                  "weather_code": [2, 3, 61, 0], "temperature_2m_max": [20, 17, 14, 16],
                  "temperature_2m_min": [10, 9, 8, 7]},
    }


def bootstrap(settings_dir: Path, *, dry_run: bool = False, fake_network: bool | None = None):
    """Import upstream ``main`` with every Chaotic module-level patch applied; return it."""
    settings_dir = Path(settings_dir)
    settings_dir.mkdir(parents=True, exist_ok=True)
    configure_env(settings_dir, dry_run=dry_run)
    root = str(upstream_root())
    if root not in sys.path:
        sys.path.append(root)
    install_decky_stub(settings_dir)
    from . import netguard  # noqa: PLC0415
    netguard.install()      # upstream sends the Codex login with urlopen: never past a redirect
    import main  # noqa: PLC0415 -- vendored upstream module, importable only after the stub
    import eink_daemon  # noqa: F401,PLC0415
    drop_dead_upstream_paths()
    from . import battery, fonts, game  # noqa: PLC0415
    if not getattr(main, "__chaotic_patched__", False):
        fonts.install(main)
        game.install(main)
        battery.install(main)
        _patch_prefer_paths(main)
        _patch_text_typos(main)
        main.__chaotic_patched__ = True
    if fake_network is None:
        fake_network = os.environ.get("CHAOTIC_EINK_FAKE_NETWORK", "").strip() == "1"
    if fake_network:
        main.fetch_ip_location = _fake_fetch_ip_location
        main.fetch_weather = _fake_fetch_weather
    return main


def drop_dead_upstream_paths() -> list[str]:
    """Upstream's modules put ``<plugin>/py_modules`` at the front of ``sys.path`` on
    import.  Chaotic ships no such directory (natives come from the runtime site), so the
    entry is dead -- and a front-of-path directory that could appear later.  Remove it
    (only while it does not exist)."""
    dead = str(upstream_root() / "py_modules")
    removed = []
    while dead in sys.path and not os.path.isdir(dead):
        sys.path.remove(dead)
        removed.append(dead)
    return removed


# Upstream V1.3 string typos fixed at runtime (the vendored files stay byte-identical):
# the performance screen title reads "PERE MON"; it means "PERF MON" (performance monitor).
TEXT_TYPOS = {"render_p2_fullscreen": {"PERE MON": "PERF MON"}}


def _patch_text_typos(main) -> list[str]:
    """Swap typo'd string constants inside upstream render functions' code objects.
    No-op (and reported) if upstream changes; never raises."""
    fixed = []
    for func_name, swaps in TEXT_TYPOS.items():
        func = getattr(main, func_name, None)
        code = getattr(func, "__code__", None)
        if code is None:
            continue
        consts = tuple(swaps.get(c, c) if isinstance(c, str) else c for c in code.co_consts)
        if consts != code.co_consts:
            try:
                func.__code__ = code.replace(co_consts=consts)
                fixed.append(func_name)
            except Exception:  # noqa: BLE001
                pass
    return fixed


def _patch_prefer_paths(main) -> None:
    """Upstream's ``_ensure_pillow`` calls ``_prefer_plugin_python_paths`` on every lazy
    Pillow load, which puts ``<plugin>/py_modules`` back at the front of ``sys.path``.
    Keep upstream's ordering for the directories that exist; never re-add a missing one."""
    original = getattr(main, "_prefer_plugin_python_paths", None)
    if original is None or getattr(original, "__chaotic__", False):
        return

    def _prefer_plugin_python_paths() -> None:
        preferred = [p for p in (main.plugin_dir, main.py_modules_dir) if os.path.isdir(p)]
        for path in preferred:
            while path in sys.path:
                sys.path.remove(path)
        for path in reversed(preferred):
            sys.path.insert(0, path)
        drop_dead_upstream_paths()

    _prefer_plugin_python_paths.__chaotic__ = True
    main._prefer_plugin_python_paths = _prefer_plugin_python_paths


def import_upstream(name: str):
    from . import netguard  # noqa: PLC0415
    netguard.install()
    root = str(upstream_root())
    if root not in sys.path:
        sys.path.append(root)
    module = __import__(name)
    drop_dead_upstream_paths()
    return module
