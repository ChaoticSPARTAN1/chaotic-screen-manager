# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Photo album: the E-Ink's album slideshow in colour, with a crossfade between photos.

Reads the albums the E-Ink side manages (``~/Pictures/Chaotic Albums/<album>/album.json`` and the
64x54 ``.chaotic/pixel/<id>.png`` it writes for every photo); this package never writes there.
The photo for a moment is chosen exactly like the E-Ink (one slot per album interval; shuffle = a
fixed order per album and day), so both panels show the same picture.

Each change is one upload: a short crossfade from the previous photo, then a hold on the new one.
GIF delays top out at 655 s, so for long intervals the photo is re-sent as a still every 10 minutes
(the scheduler sees a new ``tick_key``); the crossfade never replays.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path

from ..core.hw import Content
from ..core.schema import obj, s_str
from ..gfx.canvas import Canvas
from ..gfx.fonts import TINY
from ..gfx.png import decode_png
from .base import Screen

FADE_STEPS = 6
FADE_MS = 110
HOLD_CAP_SEC = 600               # < the GIF maximum (655.35 s)


def albums_dir() -> Path:
    value = os.environ.get("CHAOTIC_ALBUMS_DIR", "").strip()
    if value:
        return Path(value).expanduser()
    dev = os.environ.get("CHAOTIC_PIXEL_HOME")
    if dev:
        return Path(dev) / "Pictures/Chaotic Albums"
    home = Path(os.environ.get("HOME") or os.path.expanduser("~"))
    try:
        for line in (home / ".config/user-dirs.dirs").read_text().splitlines():
            if line.startswith("XDG_PICTURES_DIR="):
                value = line.split("=", 1)[1].strip().strip('"').replace("$HOME", str(home))
                if value and value != str(home):
                    return Path(value) / "Chaotic Albums"
    except OSError:
        pass
    return home / "Pictures/Chaotic Albums"


def _safe_child(root: Path, name: str) -> Path | None:
    if not name or name.startswith(".") or "/" in name or "\\" in name:
        return None
    return root / name


def load_album(name: str) -> tuple[Path, dict] | None:
    root = albums_dir()
    folders = []
    if name:
        d = _safe_child(root, name)
        folders = [d] if d else []
    elif root.is_dir():
        folders = sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith("."))
    for d in folders:
        try:
            data = json.loads((d / "album.json").read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            data.setdefault("settings", {})
            data.setdefault("photos", [])
            return d, data
    return None


def interval_of(data: dict) -> int:
    try:
        return max(60, int(data["settings"].get("interval_sec") or 300))
    except (TypeError, ValueError):
        return 300


def pick(data: dict, now: float) -> tuple[dict | None, int]:
    """Same rule as chaotic_eink.albums.pick (keep the two in step)."""
    photos = [p for p in data["photos"] if isinstance(p, dict) and not p.get("hidden")]
    if not photos:
        return None, 0
    slot = int(now // interval_of(data))
    order = list(range(len(photos)))
    if data["settings"].get("order") == "shuffle":
        random.Random(f"{data.get('name')}-{int(now // 86400)}").shuffle(order)
    i = order[slot % len(photos)]
    return photos[i], i


def photo_canvas(folder: Path, photo: dict) -> Canvas | None:
    pid = str(photo.get("id") or "")
    if not pid.isalnum():
        return None
    try:
        canvas = decode_png((folder / ".chaotic/pixel" / f"{pid}.png").read_bytes())
    except (OSError, ValueError):
        return None
    return canvas if (canvas.w, canvas.h) == (64, 54) else None


def blend(a: Canvas, b: Canvas, t: float) -> Canvas:
    out = Canvas()
    ab, bb, ob = a.buf, b.buf, out.buf
    for i in range(len(ob)):
        ob[i] = int(ab[i] + (bb[i] - ab[i]) * t + 0.5)
    return out


def message(text: str) -> Canvas:
    c = Canvas()
    for n, line in enumerate(text.split("\n")):
        c.text(TINY, 32, 18 + n * 9, line, (150, 150, 165), align="center")
    return c


class AlbumScreen(Screen):
    id = "album"
    name = "Photo album"
    description = "An E-Ink photo album in colour, crossfading to the next photo every album interval"
    params_schema = obj({"album": s_str("album name (default: the first album)")})
    badge_slot = (55, 1, 8, 5)

    def describe(self) -> dict:
        """The album option lists the albums that exist now, so the UI offers a choice (no typing)."""
        d = super().describe()
        root = albums_dir()
        names = sorted(e.name for e in root.iterdir() if e.is_dir() and not e.name.startswith(".")
                       and (e / "album.json").exists()) if root.is_dir() else []
        props = dict(d["params_schema"].get("properties") or {})
        props["album"] = {**props.get("album", {}), "enum": [""] + names}
        d["params_schema"] = {**d["params_schema"], "properties": props}
        return d

    def _album(self, ctx):
        return load_album(str(ctx.params.get("album") or "").strip())

    def tick_key(self, ctx):
        found = self._album(ctx)
        if not found:
            return ("none", int(ctx.now // 60))
        folder, data = found
        interval = interval_of(data)
        photo, _ = pick(data, ctx.now)
        try:
            stamp = (folder / "album.json").stat().st_mtime_ns
        except OSError:
            stamp = 0
        slot_start = (ctx.now // interval) * interval
        return (folder.name, stamp, (photo or {}).get("id"), int(slot_start),
                int((ctx.now - slot_start) // HOLD_CAP_SEC))

    def render(self, ctx):
        found = self._album(ctx)
        if not found:
            return Content.still(message("NO PHOTO\nALBUMS YET"), self.id)
        folder, data = found
        photo, _ = pick(data, ctx.now)
        current = photo_canvas(folder, photo) if photo else None
        if current is None:
            return Content.still(message("ALBUM IS\nEMPTY" if photo is None else "PHOTO\nNOT READY"), self.id)
        interval = interval_of(data)
        slot_start = (ctx.now // interval) * interval
        into = ctx.now - slot_start
        previous_photo, _ = pick(data, slot_start - 1)
        previous = photo_canvas(folder, previous_photo) if previous_photo else None
        if into >= HOLD_CAP_SEC or previous is None or previous == current:
            return Content.still(current, self.id)
        hold_sec = min(interval - into, HOLD_CAP_SEC - into) + 30      # outlasts the next upload
        frames = [blend(previous, current, (n + 1) / (FADE_STEPS + 1)) for n in range(FADE_STEPS)] + [current]
        delays = [FADE_MS] * FADE_STEPS + [int(min(hold_sec, 650) * 1000)]
        return Content(frames, delays, self.id, loop=False)
