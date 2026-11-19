# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The screens (faceplates) the launcher shows: the built-in E-Ink and Pixel, plus any number
of drop-ins, so a future screen (e.g. a PVM/CRT faceplate) needs no launcher code change.

A drop-in is one JSON file in ``~/.config/chaotic-launcher/faceplates.d/<id>.json``::

    {"id": "pvm", "title": "PVM",
     "exec": ["chaotic-pvm-app", "--menu"],          # name in ~/.local/bin, or an absolute path
     "status_url": "http://127.0.0.1:39172/v1/status",  # optional; JSON with connected/owner/status_text
     "preview_url": "http://127.0.0.1:39172/v1/preview.png",  # optional PNG of what the screen shows
     "screen_bg": "#000000", "order": 40}

A drop-in with a built-in's id replaces that built-in (``"hidden": true`` hides it).  Tiles are
sorted by ``order`` (E-Ink 10, Pixel 20, Photo albums 30).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import status


@dataclass
class Tile:
    id: str
    title: str
    exec: list
    status_url: str = ""
    preview_url: str = ""
    kind: str = "generic"              # which status describer to use: eink / pixel / generic
    screen_bg: str = "#06060a"
    order: int = 100
    hidden: bool = False
    # live state (filled by the hub)
    status_line: str = "…"
    level: str = "off"
    preview_png: bytes | None = field(default=None, repr=False)

    @property
    def wrapper(self) -> str:
        return self.exec[0] if self.exec else ""

    @property
    def args(self) -> list:
        return list(self.exec[1:])

    def wrapper_path(self, home: Path) -> Path:
        w = Path(self.wrapper)
        return w if w.is_absolute() else home / ".local/bin" / w

    def installed(self, home: Path) -> bool:
        return bool(self.wrapper) and os.access(self.wrapper_path(home), os.X_OK)

    def fetch(self) -> tuple[str, str, bytes | None]:
        """(status line, level, preview png) -- network I/O, call off the UI thread."""
        data = status.get_json(self.status_url) if self.status_url else None
        line, level = status.describe(self.kind, data, has_url=bool(self.status_url))
        png = status.get(self.preview_url) if (self.preview_url and data is not None) or \
            (self.preview_url and not self.status_url) else None
        return line, level, png


def builtins() -> list[Tile]:
    return [
        Tile("eink", "E-INK", ["chaotic-eink-app", "--menu"], status.EINK_URL + "/v1/chaotic/health",
             status.EINK_URL + "/v1/chaotic/frame/last.png", "eink", "#f2f0e8", 10),
        Tile("pixel", "PIXEL", ["chaotic-pixel-app"], status.PIXEL_URL + "/v1/status",
             status.PIXEL_URL + "/v1/preview.png", "pixel", "#06060a", 20),
        Tile("photos", "PHOTO ALBUMS", ["chaotic-eink-app", "--albums"], status.EINK_URL + "/v1/chaotic/albums/summary",
             status.EINK_URL + "/v1/chaotic/albums/cover.png", "generic", "#0f0f16", 30),
    ]


def dropin_dir(home: Path) -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return base / "chaotic-launcher" / "faceplates.d"


def _from_json(data: dict) -> Tile | None:
    tid, title, exe = data.get("id"), data.get("title"), data.get("exec")
    if not (isinstance(tid, str) and tid and isinstance(title, str) and title):
        return None
    if isinstance(exe, str):
        exe = [exe]
    if not (isinstance(exe, list) and exe and all(isinstance(x, str) for x in exe)):
        exe = []
    try:
        order = int(data.get("order", 100))
    except (TypeError, ValueError):
        order = 100
    return Tile(tid, title.upper(), exe, str(data.get("status_url") or ""), str(data.get("preview_url") or ""),
                str(data.get("kind") or "generic"), str(data.get("screen_bg") or "#06060a"), order,
                bool(data.get("hidden", False)))


def load(home: Path) -> list[Tile]:
    tiles = {t.id: t for t in builtins()}
    folder = dropin_dir(home)
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            tile = _from_json(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
        if tile is not None:
            tiles[tile.id] = tile
    return sorted((t for t in tiles.values() if not t.hidden), key=lambda t: (t.order, t.id))


def grid(n: int) -> tuple[int, int]:
    """(columns, rows) for n tiles: one row up to 3, then 2x2, then rows of 3, then of 4."""
    if n <= 3:
        return max(1, n), 1
    if n == 4:
        return 2, 2
    cols = 3 if n <= 6 else 4
    return cols, -(-n // cols)
