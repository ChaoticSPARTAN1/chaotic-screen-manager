# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Content push: text, media, raw pixels/frames, drawing, notification cards."""

from __future__ import annotations

import base64
import binascii

from ..core.hw import Content
from ..core.registry import OpError, op
from ..core.schema import obj, s_arr, s_bool, s_enum, s_int, s_num, s_obj, s_str
from ..gfx.canvas import FRAME_BYTES, Canvas, parse_color
from ..gfx.fonts import get_font
from ..screens.content import NOTIFY_ICONS, notify_card

DURATION = s_num("seconds to show it, then return to the screen before", minimum=1, maximum=86400)
COLOR = s_str("#rrggbb")


def _show(app, content: Content, duration_s) -> dict:
    if duration_s:
        app.scheduler.push_content(content, float(duration_s), content.label)
        return {"temporary_s": duration_s, "frames": len(content.frames)}
    app.scheduler.push_content(content, 10 ** 9, content.label)
    return {"frames": len(content.frames), "note": "shown until clear_override or another screen is set"}


def _color(v, default):
    try:
        return parse_color(v, default)
    except ValueError as exc:
        raise OpError("invalid_params", str(exc)) from None


@op("show_text", "Show text (static, or scrolling when it does not fit). With duration_s it is temporary; with "
    "persist=true it becomes the active 'text' screen.",
    obj({"text": s_str(maxLength=500), "color": COLOR, "background": COLOR,
         "font": s_enum(["tiny", "small", "big"]), "align": s_enum(["left", "center", "right"]),
         "scroll": s_enum(["auto", "always", "never"]), "speed_px_s": s_num(minimum=2, maximum=60),
         "duration_s": DURATION, "persist": s_bool(default=False)}, ["text"]), hardware=True)
def show_text(app, p):
    params = {k: p[k] for k in ("text", "color", "background", "font", "align", "scroll", "speed_px_s") if k in p}
    for k in ("color", "background"):
        if k in params:
            _color(params[k], (0, 0, 0))
    if p["persist"]:
        app.activate("text", params, persist=True)
        return {"screen": "text"}
    screen = app.screens.get("text")
    from ..screens.base import RenderContext
    content = screen.render(RenderContext(now=0, settings=app.config.settings, params=params, data={}, app=app))
    return _show(app, content, p.get("duration_s"))


@op("show_media", "Show an image or animation (PNG, GIF, JPG, BMP, SVG, video...) through the isolated asset "
    "pipeline. Prefer path; data_base64 (<= 16 MB decoded) needs filename. save_as also stores it in the library.",
    obj({"path": s_str(), "data_base64": s_str(), "filename": s_str(), "fit": s_enum(["stretch", "contain", "cover"]),
         "fps": s_num(minimum=1, maximum=30), "duration_s": DURATION, "save_as": s_str()}),
    hardware=True, body_limit=24 << 20, timeout_s=45)
def show_media(app, p):
    from .assets import _source_path
    path, temp = _source_path(app, p)
    try:
        if p.get("save_as"):
            res = app.assets.import_file(str(path), p["save_as"], p.get("fit", "stretch"), p.get("fps"))
            content = app.assets.load_content(res["name"])
        else:
            content, _notes = app.assets.convert(app.assets.check_source(str(path)), p.get("fit", "stretch"),
                                                 p.get("fps"))
    finally:
        if temp:
            path.unlink(missing_ok=True)
    content.label = "media"
    return _show(app, content, p.get("duration_s"))


def _frame_from_b64(s: str) -> Canvas:
    try:
        raw = base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        raise OpError("invalid_params", "frame is not valid base64") from None
    if len(raw) != FRAME_BYTES:
        raise OpError("invalid_params", f"a frame is {FRAME_BYTES} bytes of row-major RGB (64x54x3), got {len(raw)}")
    return Canvas.from_rgb(raw)


@op("show_pixels", "Show one raw frame: rgb_base64 = 10368 bytes, row-major RGB, 64x54.",
    obj({"rgb_base64": s_str(), "duration_s": DURATION}, ["rgb_base64"]), hardware=True)
def show_pixels(app, p):
    return _show(app, Content.still(_frame_from_b64(p["rgb_base64"]), "pixels"), p.get("duration_s"))


@op("show_frames", "Show a raw animation: frames_base64 is a list of 10368-byte RGB frames.",
    obj({"frames_base64": s_arr(s_str(), maxItems=256), "delay_ms": s_int(minimum=40, maximum=60000),
         "loop": s_bool(default=True), "duration_s": DURATION}, ["frames_base64", "delay_ms"]),
    hardware=True, body_limit=24 << 20)
def show_frames(app, p):
    frames = [_frame_from_b64(f) for f in p["frames_base64"]]
    if not frames:
        raise OpError("invalid_params", "no frames")
    return _show(app, Content(frames, [p["delay_ms"]] * len(frames), "frames", p["loop"]), p.get("duration_s"))


DRAW_OP = s_obj("{op: clear|pixel|rect|line|text|blit_asset, ...}; see the description")


@op("draw", "Compose a frame from drawing ops: {op:'clear',color?}, {op:'pixel',x,y,color}, "
    "{op:'rect',x,y,w,h,color,fill?}, {op:'line',x1,y1,x2,y2,color}, {op:'text',x,y,text,font?,color?,align?}, "
    "{op:'blit_asset',name,x,y}. base=current starts from what is shown now.",
    obj({"ops": s_arr(DRAW_OP, maxItems=2000), "duration_s": DURATION, "base": s_enum(["blank", "current"],
                                                                                      default="blank")}, ["ops"]),
    hardware=True)
def draw(app, p):
    if p["base"] == "current" and app.hw.current is not None:
        c = app.hw.current.frames[0].copy()
    else:
        c = Canvas()
    for i, d in enumerate(p["ops"]):
        kind = d.get("op")
        try:
            col = _color(d.get("color"), (255, 255, 255))
            if kind == "clear":
                c.clear(_color(d.get("color"), (0, 0, 0)))
            elif kind == "pixel":
                c.pixel(int(d["x"]), int(d["y"]), col)
            elif kind == "rect":
                c.rect(int(d["x"]), int(d["y"]), int(d["w"]), int(d["h"]), col, fill=bool(d.get("fill", True)))
            elif kind == "line":
                c.line(int(d["x1"]), int(d["y1"]), int(d["x2"]), int(d["y2"]), col)
            elif kind == "text":
                c.text(get_font(d.get("font")), int(d["x"]), int(d["y"]), str(d["text"]), col,
                       align=d.get("align", "left"))
            elif kind == "blit_asset":
                asset = app.assets.load_content(d["name"])
                if asset is None:
                    raise OpError("unknown_asset", d["name"])
                c.blit(asset.frames[0], int(d["x"]), int(d["y"]))
            else:
                raise OpError("invalid_params", f"ops[{i}]: unknown op {kind!r}")
        except (KeyError, TypeError, ValueError) as exc:
            raise OpError("invalid_params", f"ops[{i}] ({kind}): {exc}") from None
    return _show(app, Content.still(c, "draw"), p.get("duration_s"))


@op("notify", "Show a notification card for duration_s (default 6), then return to the screen.",
    obj({"text": s_str(maxLength=200), "title": s_str(maxLength=40), "color": COLOR,
         "icon": s_enum(list(NOTIFY_ICONS), default="info"), "duration_s": s_num(minimum=1, maximum=3600, default=6)},
        ["text"]), hardware=True)
def notify(app, p):
    if p.get("color"):
        _color(p["color"], (0, 0, 0))
    card = notify_card(p["text"], p.get("title", ""), p.get("color"), p["icon"])
    app.scheduler.push_content(card, p["duration_s"], "notify")
    app.events.publish("notify", {"text": p["text"]})
    return {"shown_s": p["duration_s"]}
