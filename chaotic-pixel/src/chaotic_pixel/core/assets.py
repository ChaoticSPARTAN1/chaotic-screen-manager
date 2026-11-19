# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Custom asset library and the import pipeline.

* A 64x54 GIF within the size limit is stored unchanged (after validation).
* PNG is decoded and scaled in-process (no helper needed).
* Everything else (JPG, BMP, WebP, animated GIF of another size, video) goes through
  ``ffmpeg`` and SVG through ``rsvg-convert``, both via ``run_isolated`` (own transient
  unit, own memory limit). Output: at most 256 frames of raw RGB.
* Sources up to 100 MB, by path only (or a streamed upload's temp path).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from ..gfx.canvas import HEIGHT, WIDTH, Canvas
from ..gfx.gif import decode_gif
from ..gfx.png import decode_png, encode_png
from .hw import GIF_LIMIT, Content, encode_content
from .registry import OpError

NAME_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}$")   # no leading dot, no "/" (security)


def inside(path, folder) -> bool:
    """True when ``path`` really lives under ``folder`` (symlinks and ".." resolved)."""
    try:
        real, base = Path(os.path.realpath(path)), Path(os.path.realpath(folder))
    except (OSError, ValueError):
        return False
    return base in real.parents
MAX_ASSETS = 32
MAX_SOURCE_BYTES = 100 * 1024 * 1024
MAX_FRAMES = 256
IMPORTABLE = {".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg"}
STILL_EXTS = {".jpg", ".jpeg", ".bmp", ".png", ".tif", ".tiff", ".heic", ".heif", ".avif"}
PREVIEW_ONLY = {".webp", ".avif", ".heic", ".heif", ".tif", ".tiff", ".mp4", ".webm", ".mkv", ".mov"}
FIT_FILTERS = {
    "stretch": "scale=64:54:flags=lanczos",
    "contain": "scale=64:54:force_original_aspect_ratio=decrease:flags=lanczos,pad=64:54:(ow-iw)/2:(oh-ih)/2",
    "cover": "scale=64:54:force_original_aspect_ratio=increase:flags=lanczos,crop=64:54",
}


def scale_canvas(src: Canvas, fit: str = "stretch") -> Canvas:
    """Box-ish nearest scaling to 64x54 for in-process PNGs."""
    if (src.w, src.h) == (WIDTH, HEIGHT):
        return src
    out = Canvas()
    if fit == "stretch":
        tw, th, ox, oy = WIDTH, HEIGHT, 0, 0
        sx, sy = src.w / WIDTH, src.h / HEIGHT
    else:
        f = min(WIDTH / src.w, HEIGHT / src.h) if fit == "contain" else max(WIDTH / src.w, HEIGHT / src.h)
        tw, th = max(1, round(src.w * f)), max(1, round(src.h * f))
        ox, oy = (WIDTH - tw) // 2, (HEIGHT - th) // 2
        sx = sy = 1 / f
    for y in range(HEIGHT):
        ty = y - oy
        if not 0 <= ty < th:
            continue
        for x in range(WIDTH):
            tx = x - ox
            if not 0 <= tx < tw:
                continue
            out.pixel(x, y, src.get(min(src.w - 1, int((tx + 0.5) * sx)), min(src.h - 1, int((ty + 0.5) * sy))))
    return out


class AssetStore:
    def __init__(self, paths, runner, settings=lambda: {}) -> None:
        self.dir = paths.assets_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir = paths.upload_dir
        self.runner = runner
        self.settings = settings
        self._cache: dict[str, tuple[float, Content]] = {}
        self.jobs: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ---- library -----------------------------------------------------------------------
    @staticmethod
    def _check_name(name: str) -> str:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise OpError("invalid_name", "names are 1-64 characters of A-Z a-z 0-9 . _ - (no leading dot)")
        return name

    def _gif(self, name: str) -> Path:
        return self.dir / f"{self._check_name(name)}.gif"

    def _meta(self, name: str) -> Path:
        return self.dir / f"{self._check_name(name)}.json"

    def names(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.gif"))

    def version(self, name: str) -> float:
        try:
            return self._gif(name).stat().st_mtime
        except (OSError, OpError):
            return 0.0

    def list(self) -> list[dict]:
        out = []
        for n in self.names():
            meta = {}
            try:
                meta = json.loads(self._meta(n).read_text())
            except (OSError, ValueError):
                pass
            out.append({"name": n, "type": "user", "deletable": True, "bytes": self._gif(n).stat().st_size, **meta})
        return out

    def load_content(self, name: str) -> Content | None:
        if not isinstance(name, str) or not NAME_RE.match(name):
            return None
        path = self._gif(name)
        if not path.exists():
            return None
        v = self.version(name)
        hit = self._cache.get(name)
        if hit and hit[0] == v:
            return hit[1]
        dec = decode_gif(path.read_bytes())
        content = Content([f.canvas for f in dec.frames], [f.delay_ms or 100 for f in dec.frames], name)
        self._cache[name] = (v, content)
        return content

    def delete(self, name: str) -> bool:
        found = False
        for p in (self._gif(name), self._meta(name)):
            try:
                p.unlink()
                found = True
            except FileNotFoundError:
                pass
        self._cache.pop(name, None)
        return found

    # ---- pipeline ---------------------------------------------------------------------------
    def check_source(self, path: str) -> Path:
        p = Path(path)
        if not p.is_absolute():
            raise OpError("invalid_path", "path must be absolute")
        if not p.is_file() or not os.access(p, os.R_OK):
            raise OpError("invalid_path", f"{path} is not a readable regular file")
        if p.stat().st_size > MAX_SOURCE_BYTES:
            raise OpError("too_large", f"source is larger than {MAX_SOURCE_BYTES // (1 << 20)} MB")
        return p

    def convert(self, path: Path, fit: str = "stretch", fps: float | None = None) -> tuple[Content, list[str]]:
        notes: list[str] = []
        ext = path.suffix.lower()
        with path.open("rb") as f:
            head = f.read(16)
        if head.startswith(b"GIF8"):
            dec = decode_gif(path.read_bytes(), max_frames=MAX_FRAMES)
            if (dec.width, dec.height) == (WIDTH, HEIGHT):
                notes.append("64x54 GIF used as is")
                return Content([f.canvas for f in dec.frames], [max(20, f.delay_ms or 100) for f in dec.frames],
                               path.stem), notes
        if head.startswith(b"\x89PNG"):
            try:
                src = decode_png(path.read_bytes())
                if (src.w, src.h) != (WIDTH, HEIGHT):
                    notes.append(f"scaled {src.w}x{src.h} -> 64x54 ({fit})")
                return Content.still(scale_canvas(src, fit), path.stem), notes
            except ValueError as exc:
                notes.append(f"built-in PNG decoder: {exc}; using ffmpeg")
        if ext == ".svg" or head.lstrip().startswith((b"<svg", b"<?xml")):
            return self._svg(path, fit, notes)
        return self._ffmpeg(path, fit, fps, notes)

    def _svg(self, path: Path, fit: str, notes: list[str]) -> tuple[Content, list[str]]:
        tool = self.runner.which("rsvg-convert")
        if not tool:
            raise OpError("tool_missing", "SVG import needs rsvg-convert, which is not installed")
        args = [tool, "-w", "64", "-h", "54"] + (["--keep-aspect-ratio"] if fit != "stretch" else []) + [str(path)]
        r = self.runner.run_isolated(args, mem_max="768M", timeout=60)
        if not r.ok:
            raise OpError("convert_failed", f"rsvg-convert failed: {r.err[-300:]}")
        notes.append(f"SVG rendered by rsvg-convert ({r.isolated})")
        try:
            canvas = decode_png(r.stdout)
        except ValueError as exc:
            raise OpError("convert_failed", f"rsvg-convert output: {exc}") from None
        return Content.still(scale_canvas(canvas, fit), path.stem), notes

    def _ffmpeg(self, path: Path, fit: str, fps: float | None, notes: list[str]) -> tuple[Content, list[str]]:
        tool = self.runner.which("ffmpeg")
        if not tool:
            raise OpError("tool_missing", f"{path.suffix or 'this'} files need ffmpeg, which is not installed",
                          hint="PNG and 64x54 GIF files work without ffmpeg")
        rate = fps or 10
        still = path.suffix.lower() in STILL_EXTS
        # the fps filter drops a single still image (it has no duration), so stills skip it
        vf = FIT_FILTERS.get(fit, FIT_FILTERS["stretch"]) if still else f"fps={rate},{FIT_FILTERS.get(fit, FIT_FILTERS['stretch'])}"
        args = [tool, "-nostdin", "-v", "error", "-threads", "1", "-i", str(path), "-vf", vf,
                "-frames:v", "1" if still else str(MAX_FRAMES), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        r = self.runner.run_isolated(args, mem_max="768M", timeout=60)
        if not r.ok:
            raise OpError("convert_failed", f"ffmpeg failed ({r.isolated}): {r.err[-300:] or r.returncode}")
        raw = r.stdout
        n = len(raw) // (WIDTH * HEIGHT * 3)
        if n == 0:
            raise OpError("convert_failed", "ffmpeg produced no frames")
        frames = [Canvas.from_rgb(raw[i * 10368:(i + 1) * 10368]) for i in range(n)]
        notes.append(f"converted by ffmpeg ({r.isolated}): {n} frame(s) at {rate} fps, fit {fit}")
        delays = [int(1000 / rate)] * n if n > 1 else [0]
        return Content(frames, delays, path.stem), notes

    def import_file(self, path: str, name: str | None = None, fit: str = "stretch", fps: float | None = None,
                    consume: bool = False) -> dict:
        src = self.check_source(path)
        name = name or re.sub(r"[^A-Za-z0-9._-]", "_", src.stem)[:64] or "asset"
        if not NAME_RE.match(name):
            raise OpError("invalid_name", "names are 1-64 characters of A-Z a-z 0-9 . _ -")
        if name in ("rainbow_scroll", "timer", "smiley", "heart"):
            raise OpError("invalid_name", f"{name} is a built-in asset name")
        if name not in self.names() and len(self.names()) >= MAX_ASSETS:
            raise OpError("library_full", f"the library holds at most {MAX_ASSETS} assets")
        try:
            content, notes = self.convert(src, fit, fps)
            limit = self.settings().get("safety", {}).get("max_gif_bytes", GIF_LIMIT)
            raw = src.read_bytes() if notes and notes[0] == "64x54 GIF used as is" else None
            if raw is not None and len(raw) <= limit:
                data = raw
            else:
                rep = encode_content(content, limit)
                data, notes = rep.gif, notes + rep.changes
            tmp = self._gif(name).with_suffix(".gif.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, self._gif(name))
            mean = round(sum(f.mean_channel() for f in content.frames) / len(content.frames), 1)
            meta = {"source": src.name, "frames": len(content.frames), "mean_brightness": mean,
                    "imported_at": time.time(), "fit": fit, "notes": notes}
            self._meta(name).write_text(json.dumps(meta, indent=1))
            self._cache.pop(name, None)
            return {"name": name, "bytes": len(data), **meta}
        finally:
            if consume and inside(src, self.upload_dir):
                try:
                    src.unlink()
                except OSError:
                    pass

    def probe(self, path: str, fit: str = "stretch", fps: float | None = None, scale: int = 8) -> dict:
        src = self.check_source(path)
        content, notes = self.convert(src, fit, fps)
        rep = encode_content(content, self.settings().get("safety", {}).get("max_gif_bytes", GIF_LIMIT))
        return {"frames": rep.frames, "gif_bytes": rep.bytes, "notes": notes + rep.changes,
                "png": encode_png(content.frames[0], max(1, min(16, scale)))}

    def thumbnail(self, path: str, size: int = 96) -> bytes | None:
        p = Path(path)
        try:
            with p.open("rb") as f:
                head = f.read(8)
        except OSError:
            return None
        if head.startswith(b"\x89PNG") and p.stat().st_size < 4 << 20:
            try:
                c = decode_png(p.read_bytes())
                return encode_png(scale_canvas(c, "contain"), max(1, size // 64))
            except ValueError:
                pass
        tool = self.runner.which("ffmpeg")
        if not tool:
            return None
        r = self.runner.run_isolated([tool, "-nostdin", "-v", "error", "-threads", "1", "-i", str(p), "-frames:v", "1",
                                      "-vf", f"scale={size}:{size}:force_original_aspect_ratio=decrease",
                                      "-f", "image2pipe", "-vcodec", "png", "pipe:1"], mem_max="256M", timeout=2)
        return r.stdout if r.ok and r.stdout.startswith(b"\x89PNG") else None

    # ---- streamed upload + jobs ------------------------------------------------------------------
    def new_upload_path(self, name: str) -> Path:
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:64] or "upload"
        return self.upload_dir / f"{uuid.uuid4().hex[:12]}-{safe}"

    def run_job(self, fn, wait_s: float = 40.0) -> dict:
        job_id = uuid.uuid4().hex[:10]
        job = {"id": job_id, "state": "running", "started": time.time()}
        with self._lock:
            self.jobs[job_id] = job
            for old in sorted(self.jobs, key=lambda k: self.jobs[k]["started"])[:-50]:
                self.jobs.pop(old, None)

        def work():
            try:
                job["result"] = fn()
                job["state"] = "done"
            except OpError as exc:
                job["state"], job["error"] = "failed", exc.as_dict()
            except Exception as exc:  # pragma: no cover
                job["state"], job["error"] = "failed", {"error": "internal", "message": str(exc)}

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(wait_s)
        if job["state"] == "done":
            return job["result"]
        if job["state"] == "failed":
            raise OpError(**{k: v for k, v in job["error"].items() if k in ("error", "message", "hint")})
        return {"job_id": job_id, "state": "running", "hint": "poll job_get"}

