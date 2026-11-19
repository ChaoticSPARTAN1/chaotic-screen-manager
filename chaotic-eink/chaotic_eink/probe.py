# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Runtime probe, executed in a child interpreter against a candidate site dir.

Run as ``python -B -S -P -m chaotic_eink.probe --stage N`` with
``PYTHONPATH=<candidate>:<app dir>`` and cwd ``/``.  Prints one JSON line:
``{"ok": bool, "stage": n, "error": str, "file": str, ...}``.

Stage 1: imports + module-origin check (nothing may leak in from OS site-packages).
Stage 2: render dashboard, clock, performance and agent frames from canned data and
         check each is 38,880 bytes, neither all-white nor all-black.
Stage 3: stage 2 under ``-W error::DeprecationWarning`` (the caller adds the flag;
         failures are reported as attention, never fatal).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import sysconfig
import tempfile
import traceback
from pathlib import Path

FRAME_BYTES = 648 * 480 // 8
IMPORTS = ("aiohttp", "bleak", "bleak.backends.bluezdbus.manager", "dbus_fast", "dbus_fast.message",
           "httpx", "httpcore", "h11", "PIL", "multidict", "yarl", "propcache", "frozenlist")


def _allowed_roots(site: Path, app: Path) -> list[str]:
    roots = [str(site.resolve()), str(app.resolve())]
    for key in ("stdlib", "platstdlib"):
        value = sysconfig.get_paths().get(key)
        if value:
            roots.append(str(Path(value).resolve()))
    roots.append(str(Path(sys.base_prefix).resolve() / "lib"))
    return roots


def leaked_modules(site: Path, app: Path) -> list[str]:
    roots = _allowed_roots(site, app)
    leaks = []
    for name, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if not file:
            continue
        resolved = str(Path(file).resolve())
        if not any(resolved == r or resolved.startswith(r + os.sep) for r in roots):
            leaks.append(f"{name}: {resolved}")
    return leaks


def stage1(site: Path, app: Path) -> dict:
    import importlib
    for name in IMPORTS:
        importlib.import_module(name)
    from PIL import Image, ImageFont, _imaging  # noqa: F401
    from bleak import BleakClient, BleakScanner  # noqa: F401
    from bleak.backends.bluezdbus.manager import get_global_bluez_manager  # noqa: F401
    upstream = app / "upstream"
    png = next(iter(sorted((upstream / "assets").glob("*.png"))), None)
    if png is not None:
        with Image.open(png) as image:
            image.load()
    font = ImageFont.truetype(str(app / "fonts" / "DejaVuSans.ttf"), 28)
    box = font.getbbox("Hello 12:30")
    if box[2] - box[0] < 100:
        raise RuntimeError(f"vendored font bbox too small: {box}")
    import xml.etree.ElementTree as ET
    if ET.fromstring("<a><b>1</b></a>").find("b").text != "1":
        raise RuntimeError("xml parse broken")
    sys.path.append(str(upstream))
    import display_preferences
    import weather_locations
    display_preferences.offset_label(3600)
    weather_locations.fold("Zürich")
    import aiohttp.web
    import yarl
    aiohttp.web.Application()
    yarl.URL("http://127.0.0.1:39163/v1/health")
    leaks = leaked_modules(site, app)
    if leaks:
        raise RuntimeError("modules outside the site/app/stdlib: " + "; ".join(leaks[:5]))
    return {}


def _check_frame(name: str, data: bytes | None) -> None:
    if data is None or len(data) != FRAME_BYTES:
        raise RuntimeError(f"{name}: frame has {len(data) if data else 0} bytes, expected {FRAME_BYTES}")
    if data.count(0xFF) == len(data) or data.count(0x00) == len(data):
        raise RuntimeError(f"{name}: frame is blank")


def stage2(site: Path, app: Path) -> dict:
    os.environ.setdefault("CHAOTIC_EINK_FONTS_DIR", str(app / "fonts"))
    os.environ["CHAOTIC_EINK_UPSTREAM_DIR"] = str(app / "upstream")
    from chaotic_eink import shim
    with tempfile.TemporaryDirectory(prefix="chaotic-probe-") as settings:
        main = shim.bootstrap(Path(settings), dry_run=True, fake_network=True)
        main._ensure_pillow()
        if os.environ.get("CHAOTIC_EINK_PROBE_BREAK") == "getdata":
            del main.Image.Image.getdata  # test hook: simulate a Pillow that removed the API
        from display_preferences import render_context
        settings_dict = main._normalize_settings({})
        agent = {"agentName": "Claude Code", "provider": "claude", "state": "running",
                 "currentTool": "Bash", "taskTitle": "probe", "recentToolCalls": {"Bash": 2}}
        perf = main.get_performance_snapshot({"cpu": 30, "gpu": 20, "ram": 40})
        frames = {
            "dashboard": ("dashboard", {"P0": {"bat": "80%", "fw": main.FW_VERSION}}),
            "clock": ("clock", {"data": {}}),
            "performance": ("module", {"module_id": 2, "data": perf}),
            "agent": ("module", {"module_id": main.AGENT_MODULE_ID, "data": agent}),
        }
        for name, (mode, payload) in frames.items():
            data = main._render_bytes_locally(mode, render_context(mode, payload, settings_dict))
            _check_frame(name, data)
    return {"frames": sorted(frames)}


def _innermost_file(tb, roots: list[Path]) -> str:
    found = ""
    for frame, _ in traceback.walk_tb(tb):
        filename = frame.f_code.co_filename
        if any(str(Path(filename).resolve()).startswith(str(r.resolve())) for r in roots):
            found = filename
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", type=int, default=2)
    parser.add_argument("--site", required=True)
    parser.add_argument("--app", required=True)
    args = parser.parse_args(argv)
    site, app = Path(args.site), Path(args.app)
    result = {"ok": True, "stage": args.stage, "python": sys.version.split()[0]}
    current = 1
    try:
        stage1(site, app)
        if args.stage >= 2:
            current = 2
            result.update(stage2(site, app))
    except BaseException as error:  # noqa: BLE001 -- report everything, including SystemExit
        file = _innermost_file(error.__traceback__, [site, app])
        module = getattr(error, "name", None) if isinstance(error, ImportError) else None
        if isinstance(error, SyntaxError) and error.filename:
            file = error.filename
        result.update(ok=False, failed_stage=current, error=f"{type(error).__name__}: {error}",
                      file=file, module=module, warning=isinstance(error, Warning))
    sys.stdout.write(json.dumps(result) + "\n")
    sys.stdout.flush()
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
