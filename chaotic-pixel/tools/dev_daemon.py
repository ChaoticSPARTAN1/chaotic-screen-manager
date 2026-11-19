#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""A dev daemon on the virtual panel, owning it, until --seconds elapse or SIGTERM.

    CHAOTIC_PIXEL_HOME=/tmp/dev CHAOTIC_PIXEL_PORT=39157 python3 tools/dev_daemon.py --seconds 120
Uses the in-memory DevSystemd, so no real unit is touched; refuses to run without CHAOTIC_PIXEL_HOME.
"""
import argparse
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chaotic_pixel.api.client import call  # noqa: E402
from chaotic_pixel.core import log  # noqa: E402
from chaotic_pixel.core.daemon import App  # noqa: E402
from chaotic_pixel.devtools.virtual_panel import VirtualPanel  # noqa: E402
from chaotic_pixel.paths import Paths  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--seconds", type=float, default=300)
ap.add_argument("--no-takeover", action="store_true")
a = ap.parse_args()
if not os.environ.get("CHAOTIC_PIXEL_HOME"):
    sys.exit("set CHAOTIC_PIXEL_HOME to a scratch directory")
log.setup(None, stderr=False)
vp = VirtualPanel(Path(os.environ["CHAOTIC_PIXEL_HOME"]) / "panel")
app = App(Paths.from_env(), port_device=vp.slave_path, power_monitor=False)
app.start()
if not a.no_takeover:
    call(app.paths.base_url, "takeover", {"confirm": True})
print(f"dev daemon on {app.paths.base_url} (panel {vp.slave_path})", flush=True)
stop = {"x": False}
signal.signal(signal.SIGTERM, lambda *_: stop.update(x=True))
t0 = time.time()
while not stop["x"] and time.time() - t0 < a.seconds:
    time.sleep(0.2)
app.shutdown()
vp.close()
