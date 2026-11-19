#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Run a virtual JSAUX PIXEL on a pty (prints the slave path; received GIFs/PNGs go to --out).

    python3 tools/virtual_panel.py --out /tmp/vp &
    CHAOTIC_PIXEL_HOME=/tmp/dev python3 src/main.py daemon --port-device /dev/pts/N
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chaotic_pixel.devtools.virtual_panel import main  # noqa: E402

raise SystemExit(main())
