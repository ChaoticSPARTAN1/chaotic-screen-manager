# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Photo album slideshow: one photo at a time from ~/Pictures/Chaotic Albums/<album>, the next one
every album interval (1 min .. 24 h), in order or shuffled, optional caption.  Each photo is drawn
with its E-Ink tuning (auto-tune + manual adjustments from the album manager).  The top strip stays
white so the brand mark, agent badge and battery never cover a photo."""
from __future__ import annotations

from .. import albums
from . import ScreenError, _draw

ID = "album"
TITLE = "Photo album"
REFRESH_SECONDS = 300                 # fallback; the album's own interval wins (refresh_for)
OPTIONS = {"album": {"type": "string", "default": ""}}


def _album_name(options: dict) -> str:
    name = (options.get("album") or "").strip()
    if name:
        return name
    listed = albums.list_albums()
    if not listed:
        raise ScreenError("no photo albums yet: create one in Chaotic Screen Manager → Photo albums")
    return listed[0]["folder"]


def refresh_for(options: dict) -> int:
    try:
        return max(60, int(albums.load(_album_name(options))["settings"]["interval_sec"]))
    except (albums.AlbumError, ScreenError, ValueError, OSError):
        return REFRESH_SECONDS


def render(ctx):
    name = _album_name(ctx.options)
    try:
        data = albums.load(name)
    except albums.AlbumError as error:
        raise ScreenError(str(error)) from error
    photo, _index = albums.pick(data, ctx.now.timestamp())
    if photo is None:
        image, draw = _draw.canvas(ctx.main)
        draw.text((_draw.W // 2, _draw.H // 2 - 14), data.get("name") or name, fill="black",
                  font=ctx.main.F(30), anchor="mm")
        draw.text((_draw.W // 2, _draw.H // 2 + 26), "This album is empty: add photos in Chaotic Screen Manager",
                  fill="black", font=ctx.main.FR(18), anchor="mm")
        return image
    return albums.render_eink(name, photo, caption=albums.caption_for(data, photo), fonts=ctx.main.F)
