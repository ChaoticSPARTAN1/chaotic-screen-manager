#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Helper: print FPS, its source and the sampler state (the same fields as the fps_debug op) once
per second. Opens no serial port and talks to no daemon; Ctrl+C to stop.

    python3 tools/fps_probe.py [--seconds N] [--json]

Sources can be limited for this process only (the daemon's config is not read here):
    CHAOTIC_PIXEL_FPS_SOURCES=gamescope_control,x_present   allow-list
    CHAOTIC_PIXEL_FPS_NO_GAMESCOPE=1                        never connect to gamescope
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chaotic_pixel.core.spawn import Runner  # noqa: E402
from chaotic_pixel.data.base import ProviderEnv  # noqa: E402
from chaotic_pixel.data.fps import FpsProvider  # noqa: E402
from chaotic_pixel.paths import Paths  # noqa: E402


def summary(v: dict, d: dict) -> str:
    g = d.get("game") or {}
    gc = d.get("gamescope_control") or {}
    xp = d.get("x_present") or {}
    sess = d.get("session") or {}
    return (f"{time.strftime('%H:%M:%S')} fps={v['fps']} source={v['fps_source']} "
            f"refresh={v['refresh_rate']} ({v['refresh_source']}) game={g.get('comm')}:{g.get('app_id')}"
            f"[{g.get('id_source')}] wire={g.get('wire_app_id')} gamescope={sess.get('gamescope_mode')}"
            f"/{sess.get('wayland_name')} gs_ctl={gc.get('status')} ok={gc.get('replies_ok')} "
            f"to={gc.get('timeouts')} xp={xp.get('status')} mangohud={d.get('mangohud')}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seconds", type=int, default=0, help="stop after N seconds (0 = until Ctrl+C)")
    ap.add_argument("--json", action="store_true", help="one JSON object per line: value + full debug")
    a = ap.parse_args(argv)
    p = FpsProvider()
    p.env = ProviderEnv(paths=Paths.from_env(), runner=Runner(), settings=lambda: {})
    t0 = time.time()
    try:
        while not a.seconds or time.time() - t0 < a.seconds:
            v = p.poll()
            if a.json:
                print(json.dumps({"value": v, "debug": p.debug}, default=str), flush=True)
            else:
                print(summary(v, p.debug), flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        p.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
