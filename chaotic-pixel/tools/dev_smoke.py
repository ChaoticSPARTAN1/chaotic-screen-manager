#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Dev smoke run: a dev daemon (scratch CHAOTIC_PIXEL_HOME) driving the virtual panel.

    CHAOTIC_PIXEL_HOME=/tmp/x python3 tools/dev_smoke.py
Refuses to run without CHAOTIC_PIXEL_HOME (a dev instance never touches real units or ttys).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chaotic_pixel.api.client import call  # noqa: E402
from chaotic_pixel.core import log  # noqa: E402
from chaotic_pixel.core.daemon import App  # noqa: E402
from chaotic_pixel.devtools.virtual_panel import VirtualPanel  # noqa: E402
from chaotic_pixel.paths import Paths  # noqa: E402

STEPS = [("set_screen", {"id": "dashboard"}), ("notify", {"text": "hello world", "duration_s": 2}),
         ("set_brightness", {"percent": 50}), ("countdown_start", {"preset": "5m"}),
         ("agent_event", {"source": "claude", "event": "UserPromptSubmit", "session_id": "s1"}),
         ("list_screens", {}), ("performance_get", {}), ("screen_cycle", {}), ("get_preview", {"scale": 2}),
         ("handback", {"confirm": True})]


def main() -> int:
    if not os.environ.get("CHAOTIC_PIXEL_HOME"):
        print("set CHAOTIC_PIXEL_HOME to a scratch directory", file=sys.stderr)
        return 2
    os.environ.setdefault("CHAOTIC_PIXEL_PORT", "39158")
    log.setup(None)
    vp = VirtualPanel(Path(os.environ["CHAOTIC_PIXEL_HOME"]) / "panel")
    app = App(Paths.from_env(), port_device=vp.slave_path, power_monitor=False)
    app.start()
    u = app.paths.base_url
    try:
        print("owner:", call(u, "get_status")["owner"])
        r = call(u, "takeover", {"confirm": True})
        print("takeover", r.get("ok"), r.get("error"), r.get("message"))
        time.sleep(1.5)
        print("panel power/brightness", vp.state.power, vp.state.brightness, "gifs", len(vp.state.gifs))
        for name, params in STEPS:
            t = time.time()
            r = call(u, name, params)
            print(f"{name:18} ok={r.get('ok')} {r.get('error') or ''} {str(r.get('message', ''))[:70]} "
                  f"{time.time() - t:.2f}s")
        time.sleep(1)
        print("gifs", len(vp.state.gifs), "session errors", vp.state.session_errors, "brightness", vp.state.brightness)
        st = app.status()
        print(json.dumps({k: st[k] for k in ("owner", "connected", "screen", "uploads", "shadow_reason")}))
    finally:
        app.shutdown()
        vp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
