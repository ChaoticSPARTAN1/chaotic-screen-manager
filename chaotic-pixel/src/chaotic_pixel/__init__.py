# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Chaotic Pixel: an open, Decky-free driver for the JSAUX PIXEL 64x54 LED faceplate."""

from pathlib import Path as _Path

try:
    __version__ = (_Path(__file__).resolve().parents[2] / "VERSION").read_text().strip()
except OSError:  # installed copy without the VERSION file next to src/
    __version__ = "0.1.3"
