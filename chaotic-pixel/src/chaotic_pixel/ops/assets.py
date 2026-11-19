# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Asset library, import pipeline, folder browser and preview operations."""

from __future__ import annotations

from ..core.assets import inside

import base64
import binascii
import os
from pathlib import Path

from ..core import fsbrowse
from ..core.registry import OpError, op
from ..core.schema import obj, s_arr, s_bool, s_enum, s_int, s_num, s_str
from ..gfx.png import encode_png
from ..screens.content import BUILTINS, builtin_content
from . import png_result

FIT = s_enum(["stretch", "contain", "cover"], default="stretch")
MAX_B64_DECODED = 16 << 20


def _source_path(app, p) -> tuple[Path, bool]:
    """Return (path, is_temp). data_base64 is decoded in blocks straight to a temp file."""
    if p.get("path"):
        return Path(p["path"]), False
    data = p.get("data_base64")
    if not data:
        raise OpError("invalid_params", "give path (preferred) or data_base64 + filename")
    if len(data) * 3 // 4 > MAX_B64_DECODED:
        raise OpError("too_large", "data_base64 is limited to 16 MB decoded; use path or PUT /v1/upload/<name>")
    out = app.assets.new_upload_path(p.get("filename") or "upload.bin")
    try:
        with open(out, "wb") as f:
            for i in range(0, len(data), 1 << 16):
                f.write(base64.b64decode(data[i:i + (1 << 16)], validate=True))
    except (binascii.Error, ValueError):
        out.unlink(missing_ok=True)
        raise OpError("invalid_params", "data_base64 is not valid base64 (send it in one piece, no newlines)") from None
    return out, True


@op("asset_list", "Library assets plus the four built-ins (rainbow_scroll, timer, smiley, heart; not deletable). "
    "Built-ins are 'Chaotic extra, no stock golden' until the stock capture shows them.", read_only=True)
def asset_list(app, p):
    selected = app.config.get("custom.asset")
    builtins = [{"name": n, "type": "builtin", "deletable": False, "stock_golden": False,
                 "frames": len(builtin_content(n).frames)} for n in BUILTINS]
    items = builtins + app.assets.list()
    for it in items:
        it["selected"] = it["name"] == selected
    return {"assets": items, "max_assets": 32}


@op("asset_import", "Add an image/animation to the library (fit: stretch|contain|cover). Prefer path; "
    "data_base64 is limited to 16 MB decoded. Long conversions return job_id (poll job_get).",
    obj({"path": s_str(), "data_base64": s_str(), "filename": s_str(), "name": s_str(), "fit": FIT,
         "fps": s_num(minimum=1, maximum=30)}), body_limit=24 << 20)
def asset_import(app, p):
    path, temp = _source_path(app, p)
    consume = temp or inside(path, app.assets.upload_dir)   # resolved, not a string prefix

    def work():
        return app.assets.import_file(str(path), p.get("name"), p["fit"], p.get("fps"), consume=consume)

    res = app.assets.run_job(work)
    app.scheduler.force()
    return res


@op("asset_probe", "Run the import pipeline without storing; returns a PNG preview and what would change.",
    obj({"path": s_str(), "fit": FIT, "fps": s_num(minimum=1, maximum=30),
         "scale": s_int(minimum=1, maximum=16, default=8)}, ["path"]), read_only=True, image=True)
def asset_probe(app, p):
    r = app.assets.probe(p["path"], p["fit"], p.get("fps"), p["scale"])
    png = r.pop("png")
    return png_result(png, **r)


@op("fs_browse", "Read-only folder listing for the import browser: directories and image files with size, mtime "
    "and importable flag. Roots outside $HOME, /run/media and /tmp need confirm.",
    obj({"path": s_str(), "filter": s_enum(["images", "all"], default="images"), "confirm": s_bool(default=False)}),
    read_only=True, local=True)
def fs_browse(ctx, p):
    return fsbrowse.browse(p.get("path"), ctx.paths.home, p["filter"] == "images", p["confirm"])


@op("asset_thumbnails", "PNG thumbnails (base64) for up to 12 paths, each made with a 2 s limit.",
    obj({"paths": s_arr(s_str(), maxItems=12), "size": s_int(minimum=16, maximum=256, default=96)}, ["paths"]),
    read_only=True)
def asset_thumbnails(app, p):
    out = []
    for path in p["paths"]:
        png = app.assets.thumbnail(path, p["size"]) if os.path.isfile(path) else None
        out.append({"path": path, "png_base64": base64.b64encode(png).decode() if png else None})
    return {"thumbnails": out}


@op("job_get", "State and result of a background conversion.", obj({"job_id": s_str()}, ["job_id"]), read_only=True)
def job_get(app, p):
    job = app.assets.jobs.get(p["job_id"])
    if job is None:
        raise OpError("unknown_job", p["job_id"])
    return {k: v for k, v in job.items() if k in ("id", "state", "result", "error", "started")}


@op("asset_select", "Choose the asset the 'custom' screen shows (and show it unless activate=false).",
    obj({"name": s_str(), "activate": s_bool(default=True)}, ["name"]), hardware=True)
def asset_select(app, p):
    if p["name"] not in BUILTINS and p["name"] not in app.assets.names():
        raise OpError("unknown_asset", p["name"], hint="asset_list shows the names")
    app.config.set("custom.asset", p["name"])
    if p["activate"]:
        app.activate("custom")
    app.scheduler.force()
    return {"selected": p["name"]}


@op("asset_delete", "Remove an asset from the library (built-ins cannot be deleted).",
    obj({"name": s_str()}, ["name"]), destructive=True)
def asset_delete(app, p):
    if p["name"] in BUILTINS:
        raise OpError("builtin", "built-in assets cannot be deleted")
    if not app.assets.delete(p["name"]):
        raise OpError("unknown_asset", p["name"])
    if app.config.get("custom.asset") == p["name"]:
        app.config.set("custom.asset", "rainbow_scroll")
    app.scheduler.force()
    return {"deleted": p["name"]}


@op("asset_preview", "PNG preview of an asset's first frame.",
    obj({"name": s_str(), "scale": s_int(minimum=1, maximum=16, default=8)}, ["name"]), read_only=True, image=True)
def asset_preview(app, p):
    content = builtin_content(p["name"]) if p["name"] in BUILTINS else app.assets.load_content(p["name"])
    if content is None:
        raise OpError("unknown_asset", p["name"])
    return png_result(encode_png(content.frames[0], p["scale"]), frames=len(content.frames))
