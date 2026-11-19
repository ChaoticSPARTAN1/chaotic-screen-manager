# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Photo albums for the E-Ink (and the Pixel): storage, E-Ink auto-tune, adjustments, rendering.

Layout (``paths.albums_dir()`` = ~/Pictures/Chaotic Albums, under /home so SteamOS updates never
touch it; never inside the code folder, so photos can never end up in a repository)::

    Chaotic Albums/<Album Name>/album.json        settings + photo list + per-photo adjustments
    Chaotic Albums/<Album Name>/<original files>  untouched copies of what was added
    Chaotic Albums/<Album Name>/.chaotic/pixel/<id>.png   64x54 colour version for the Pixel

Originals are never modified: every adjustment is a setting, applied when the frame is drawn.
Auto-tune runs on the machine (no network): levels from the histogram, gamma toward a mid-grey
median, contrast for flat photos, sharpening, the dithering that suits the picture, and a crop
centred on the busiest (most detailed) part.  Manual values always override auto values.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
import shutil
import threading
import time
import uuid
from functools import wraps
from pathlib import Path

from . import paths

EINK_W, EINK_H = 648, 480
STATUS_H = 42            # top strip kept white: brand mark, agent badge and battery never cover a photo
CAPTION_H = 30
PIXEL_W, PIXEL_H = 64, 54
SUPPORTED = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff")
DITHERS = ("atkinson", "floyd", "ordered", "threshold")
FITS = ("cover", "contain")
PADS = ("blur", "white", "black")          # what fills the frame when a photo is zoomed out
ORDERS = ("sequence", "shuffle")
CAPTIONS = ("none", "caption", "date", "album")

DEFAULTS = {"black": 0, "white": 255, "gamma": 1.0, "brightness": 0, "contrast": 0, "shadows": 0,
            "clarity": 0, "sharpen": 0, "dither": "atkinson", "threshold": 128, "invert": False,
            "fit": "cover", "pad": "white", "focus_x": 0.5, "focus_y": 0.5, "zoom": 1.0, "rotate": 0,
            "trim_l": 0.0, "trim_t": 0.0, "trim_r": 0.0, "trim_b": 0.0}
LIMITS = {"black": (0, 254), "white": (1, 255), "gamma": (0.3, 3.0), "brightness": (-100, 100),
          "contrast": (-100, 100), "shadows": (0, 100), "clarity": (0, 100), "sharpen": (0, 100),
          "threshold": (1, 254), "focus_x": (0.0, 1.0), "focus_y": (0.0, 1.0), "zoom": (0.5, 4.0),
          "trim_l": (0.0, 0.45), "trim_t": (0.0, 0.45), "trim_r": (0.0, 0.45), "trim_b": (0.0, 0.45)}
FRAME_KEYS = ("focus_x", "focus_y", "zoom")   # set by hand -> the hand framing wins over auto framing
AUTO_VERSION = 2                               # bump when auto-tune/framing improves: "Re-tune all" finds old ones
MIN_SPAN = 110
WHITE_FLOOR = 235
GAMMA_LIFT_MAX = 1.15
PORTRAIT_FOCUS_Y = 0.42
EINK_ASPECT = EINK_W / (EINK_H - STATUS_H)      # the photo box under the status strip (1.48)
ALBUM_DEFAULTS = {"interval_sec": 300, "order": "sequence", "caption": "none"}


class AlbumError(ValueError):
    pass


_LOCK = threading.RLock()
# Decoding is the expensive, memory-hungry step: at most two at once, and nothing huge.
_DECODE = threading.BoundedSemaphore(2)
MAX_PIXELS = 64_000_000          # after JPEG draft scaling; a 200 MP phone JPEG decodes at 1/4
DRAFT_SIZE = (3000, 3000)        # JPEGs larger than this decode at a reduced scale (E-Ink is 648 px)
MAX_ADD_FILES = 2000             # one add call: images copied
MAX_ADD_SCAN = 50_000            # one add call: directory entries looked at
REVIEW_RE = re.compile(r"[^\w .:+-]")


def _locked(fn):
    """album.json is read-modify-written: one change at a time (uploads arrive in parallel)."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return wrapper


def _pil():
    from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps, ImageStat  # noqa: PLC0415
    return Image, ImageChops, ImageEnhance, ImageFilter, ImageOps, ImageStat


# -- storage ---------------------------------------------------------------------------------

def root() -> Path:
    return paths.albums_dir()


def slug(name: str) -> str:
    """A safe folder name: letters, digits, spaces, - _ ( ) . ; no leading dot or slash."""
    cleaned = re.sub(r"[^\w \-().]", "", str(name or ""), flags=re.UNICODE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:60].strip(" .")
    if not cleaned:
        raise AlbumError("album name must contain letters or digits")
    return cleaned


def album_dir(name: str) -> Path:
    d = root() / slug(name)
    if d.parent.resolve() != root().resolve():
        raise AlbumError("invalid album name")
    return d


def _meta_path(name: str) -> Path:
    return album_dir(name) / "album.json"


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    os.replace(tmp, path)


def load(name: str) -> dict:
    p = _meta_path(name)
    if not p.exists():
        raise AlbumError(f"no album named {name!r}")
    data = json.loads(p.read_text())
    data.setdefault("settings", {})
    for k, v in ALBUM_DEFAULTS.items():
        data["settings"].setdefault(k, v)
    # album.json is data from disk (a copied or hand-edited album): a photo's file must be a plain
    # name inside this folder, or it could point the previews / Remove at any file.
    data["photos"] = [ph for ph in data.get("photos") or [] if isinstance(ph, dict) and _plain_name(ph.get("file"))]
    return data


def _plain_name(name) -> bool:
    return (isinstance(name, str) and bool(name) and Path(name).name == name
            and not name.startswith(".") and "\x00" not in name)


def save(name: str, data: dict) -> None:
    _atomic_json(_meta_path(name), data)


def list_albums() -> list[dict]:
    out = []
    r = root()
    if not r.is_dir():
        return out
    for d in sorted(r.iterdir()):
        if d.is_dir() and (d / "album.json").exists() and not d.name.startswith("."):
            try:
                a = load(d.name)
            except (AlbumError, ValueError, OSError):
                continue
            visible = [p for p in a["photos"] if not p.get("hidden")]
            out.append({"name": a.get("name", d.name), "folder": d.name, "photos": len(a["photos"]),
                        "visible": len(visible), "cover": a.get("cover") or (visible[0]["id"] if visible else None),
                        "settings": a["settings"]})
    return out


@_locked
def create(name: str) -> dict:
    d = album_dir(name)
    if (d / "album.json").exists():
        raise AlbumError(f"album {name!r} already exists")
    data = {"name": str(name).strip(), "created": round(time.time()), "settings": dict(ALBUM_DEFAULTS),
            "photos": [], "cover": None}
    save(d.name, data)
    return data


@_locked
def rename(name: str, new_name: str) -> dict:
    src, dst = album_dir(name), album_dir(new_name)
    if dst.exists() and dst != src:
        raise AlbumError(f"album {new_name!r} already exists")
    data = load(name)
    data["name"] = str(new_name).strip()
    if dst != src:
        src.rename(dst)
    save(dst.name, data)
    return data


@_locked
def remove_album(name: str) -> str:
    """Move the album folder to the desktop trash (recoverable), never a hard delete."""
    d = album_dir(name)
    if not d.exists():
        raise AlbumError(f"no album named {name!r}")
    if paths.home_override() is None and shutil.which("gio"):
        import subprocess  # noqa: PLC0415
        r = subprocess.run(["gio", "trash", str(d)], capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            return "moved to Trash"
    target = (paths.home_override() or Path.home()) / ".local/share/Trash/files" / f"{d.name}-{int(time.time())}"
    target.parent.mkdir(parents=True, exist_ok=True)
    d.rename(target)
    return f"moved to {target}" if paths.home_override() else "moved to Trash"


@_locked
def settings(name: str, **changes) -> dict:
    data = load(name)
    s = data["settings"]
    if "interval_sec" in changes:
        s["interval_sec"] = max(60, min(86400, int(changes["interval_sec"])))
    if "order" in changes:
        if changes["order"] not in ORDERS:
            raise AlbumError(f"order must be one of {', '.join(ORDERS)}")
        s["order"] = changes["order"]
    if "caption" in changes:
        if changes["caption"] not in CAPTIONS:
            raise AlbumError(f"caption must be one of {', '.join(CAPTIONS)}")
        s["caption"] = changes["caption"]
    if "cover" in changes:
        data["cover"] = find(data, changes["cover"])["id"] if changes["cover"] else None
    save(name, data)
    return data


# -- photos ------------------------------------------------------------------------------------

def _sha12(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()[:12]


def _open(path: Path):
    with _DECODE:
        return _decode(path)


def _decode(path: Path):
    Image, _c, _e, _f, ImageOps, _s = _pil()
    try:
        img = Image.open(path)
        if img.format == "JPEG":
            img.draft("RGB", DRAFT_SIZE)
        if img.size[0] * img.size[1] > MAX_PIXELS:       # checked before any pixel is decoded
            raise AlbumError(f"{path.name} is too large ({img.size[0]}x{img.size[1]})")
        img.load()
    except AlbumError:
        raise
    except Exception as error:  # noqa: BLE001
        hint = " (HEIC/HEIF from iPhones is not supported: export as JPEG)" if path.suffix.lower() in (
            ".heic", ".heif") else ""
        raise AlbumError(f"cannot read {path.name}: {error}{hint}") from error
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[3])
        img = bg
    return img.convert("RGB")


def _scan_folder(top: Path) -> list[Path]:
    """Images under ``top`` (no hidden folders, no symlinked folders), with a bound on the walk."""
    found, seen = [], 0
    for base, dirs, names in os.walk(top):                  # os.walk does not follow symlinks
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        seen += len(dirs) + len(names)
        if seen > MAX_ADD_SCAN:
            raise AlbumError(f"{top} holds too many files to scan; pick a smaller folder")
        found += [Path(base) / n for n in sorted(names)
                  if not n.startswith(".") and Path(n).suffix.lower() in SUPPORTED and (Path(base) / n).is_file()]
        if len(found) > MAX_ADD_FILES:
            raise AlbumError(f"{top} holds more than {MAX_ADD_FILES} images; pick a smaller folder")
    return found


@_locked
def add_photos(name: str, sources: list[str], *, source: str = "local", auto: bool = True,
               captions: dict | None = None) -> dict:
    """Copy image files (or every image in given folders) into the album; returns added/skipped."""
    data = load(name)
    d = album_dir(name)
    have = {p["id"] for p in data["photos"]}
    files: list[Path] = []
    for raw in sources:
        p = Path(str(raw)).expanduser()
        if p.is_dir():
            files += _scan_folder(p)
        elif p.is_file():
            files.append(p)
        else:
            raise AlbumError(f"not found: {p}")
    if len(files) > MAX_ADD_FILES:
        raise AlbumError(f"{len(files)} images is too many for one add (limit {MAX_ADD_FILES})")
    captions = {str(k): str(v)[:120] for k, v in (captions or {}).items()} if isinstance(captions, dict) else {}
    added, skipped, errors = [], [], []
    for f in files:
        if f.suffix.lower() not in SUPPORTED and f.suffix.lower() not in (".heic", ".heif"):
            skipped.append({"file": f.name, "why": "not an image"})
            continue
        try:
            pid = _sha12(f)
            if pid in have:
                skipped.append({"file": f.name, "why": "already in album"})
                continue
            img = _open(f)
            dest = d / f.name
            n = 1
            while dest.exists():
                dest = d / f"{f.stem}-{n}{f.suffix}"
                n += 1
            if f.resolve() != dest.resolve():
                shutil.copy2(f, dest)
            entry = {"id": pid, "file": dest.name, "added": round(time.time()), "source": source,
                     "hidden": False, "caption": captions.get(f.name, ""),
                     "taken": _taken(f), "size": list(img.size),
                     "auto": auto_tune(img) if auto else {}, "subject": find_subject(img) if auto else None,
                     "auto_v": AUTO_VERSION if auto else 0, "adjust": {}, "reviewed": None}
            data["photos"].append(entry)
            have.add(pid)
            _write_pixel(d, entry, img)
            added.append({"id": pid, "file": dest.name})
        except AlbumError as error:
            errors.append(str(error))
    if data["photos"] and not data.get("cover"):
        data["cover"] = data["photos"][0]["id"]
    save(name, data)
    return {"album": data.get("name"), "added": added, "skipped": skipped, "errors": errors}


def add_bytes(name: str, filename: str, blob: bytes, *, source: str = "upload") -> dict:
    """Store one uploaded file (from the album manager) and add it."""
    safe = re.sub(r"[^\w\-.() ]", "_", Path(filename or "photo.jpg").name)[:80] or "photo.jpg"
    if Path(safe).suffix.lower() not in SUPPORTED + (".heic", ".heif"):
        raise AlbumError(f"{safe}: not a supported image type")
    tmp_dir = paths.state_dir() / "album-upload"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / uuid.uuid4().hex[:8] / safe          # parallel uploads never share a file
    tmp.parent.mkdir()
    tmp.write_bytes(blob)
    try:
        return add_photos(name, [str(tmp)], source=source)
    finally:
        tmp.unlink(missing_ok=True)
        tmp.parent.rmdir()


def _taken(path: Path) -> str:
    try:
        Image = _pil()[0]
        with Image.open(path) as img:
            exif = img.getexif()
            value = exif.get(36867) or exif.get(306) or ""
            return str(value)[:10].replace(":", "-") if value else ""
    except Exception:  # noqa: BLE001
        return ""


def find(data: dict, pid: str) -> dict:
    for p in data["photos"]:
        if p["id"] == pid:
            return p
    raise AlbumError(f"no photo {pid!r} in this album")


def effective(photo: dict) -> dict:
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (photo.get("auto") or {}).items() if k in DEFAULTS})
    out.update({k: v for k, v in (photo.get("adjust") or {}).items() if k in DEFAULTS})
    return clean(out)


def clean(adj: dict) -> dict:
    out = {}
    for k, v in adj.items():
        if k not in DEFAULTS:
            raise AlbumError(f"unknown adjustment {k!r}")
        if k in LIMITS:
            lo, hi = LIMITS[k]
            v = max(lo, min(hi, float(v)))
            if isinstance(DEFAULTS[k], int) and not isinstance(DEFAULTS[k], bool):
                v = int(round(v))
        elif k == "dither" and v not in DITHERS:
            raise AlbumError(f"dither must be one of {', '.join(DITHERS)}")
        elif k == "fit" and v not in FITS:
            raise AlbumError(f"fit must be one of {', '.join(FITS)}")
        elif k == "pad" and v not in PADS:
            raise AlbumError(f"pad must be one of {', '.join(PADS)}")
        elif k == "rotate":
            v = int(v) % 360 // 90 * 90
        elif k == "invert":
            v = bool(v)
        out[k] = v
    if "black" in out and "white" in out and out["black"] >= out["white"]:
        out["white"] = min(255, out["black"] + 1)
    return out


@_locked
def update_photo(name: str, pid: str, *, adjust: dict | None = None, replace: bool = False,
                 hidden: bool | None = None, caption: str | None = None, reviewed: str | None = None,
                 clear: list | None = None) -> dict:
    """Manual adjustments always win over auto values; ``clear`` drops chosen manual keys again
    (e.g. the three framing keys -> back to auto framing)."""
    data = load(name)
    photo = find(data, pid)
    if adjust is not None or clear:
        merged = {} if replace else dict(photo.get("adjust") or {})
        merged.update(adjust or {})
        for key in clear or ():
            merged.pop(key, None)
        photo["adjust"] = clean(merged)
    if hidden is not None:
        photo["hidden"] = bool(hidden)
    if caption is not None:
        photo["caption"] = str(caption)[:120]
    if reviewed is not None:
        photo["reviewed"] = REVIEW_RE.sub("", str(reviewed))[:40] or None
    save(name, data)
    _write_pixel(album_dir(name), photo, None)
    return photo


@_locked
def retune(name: str, pid: str, *, keep_manual: bool = False) -> dict:
    """Auto-tune again from the untouched original; manual values are dropped unless keep_manual."""
    data = load(name)
    photo = find(data, pid)
    _retune_photo(album_dir(name), photo, keep_manual)
    save(name, data)
    return photo


def _retune_photo(d: Path, photo: dict, keep_manual: bool) -> None:
    img = _open(d / photo["file"])
    photo["auto"] = auto_tune(img)
    photo["subject"] = find_subject(img)
    photo["auto_v"] = AUTO_VERSION
    photo["size"] = list(img.size)
    if not keep_manual:
        photo["adjust"] = {}
    _write_pixel(d, photo, img)


@_locked
def retune_all(name: str, *, keep_manual: bool = True, only_outdated: bool = False) -> dict:
    """Reprocess every photo from its original (after an auto-tune improvement, or to start over)."""
    data = load(name)
    d = album_dir(name)
    done, errors = [], []
    for photo in data["photos"]:
        if only_outdated and photo.get("auto_v", 1) >= AUTO_VERSION:
            continue
        try:
            _retune_photo(d, photo, keep_manual)
            done.append(photo["id"])
        except (AlbumError, OSError) as error:
            errors.append(f"{photo.get('file')}: {error}")
    save(name, data)
    return {"album": data.get("name"), "retuned": done, "errors": errors, "kept_manual": keep_manual}


def outdated(data: dict) -> int:
    return sum(1 for p in data["photos"] if p.get("auto_v", 1) < AUTO_VERSION)


@_locked
def remove_photo(name: str, pid: str, *, delete_file: bool = False) -> dict:
    data = load(name)
    photo = find(data, pid)
    data["photos"] = [p for p in data["photos"] if p["id"] != pid]
    if data.get("cover") == pid:
        data["cover"] = data["photos"][0]["id"] if data["photos"] else None
    save(name, data)
    d = album_dir(name)
    (d / ".chaotic/pixel" / f"{pid}.png").unlink(missing_ok=True)
    if delete_file:
        f = d / photo["file"]
        if f.exists():
            trash = (paths.home_override() or Path.home()) / ".local/share/Trash/files"
            trash.mkdir(parents=True, exist_ok=True)
            f.rename(trash / f"{int(time.time())}-{f.name}")
    return {"removed": pid, "file_moved_to_trash": bool(delete_file)}


@_locked
def reorder(name: str, ids: list[str]) -> dict:
    data = load(name)
    by_id = {p["id"]: p for p in data["photos"]}
    ordered = [by_id[i] for i in ids if i in by_id]
    ordered += [p for p in data["photos"] if p["id"] not in set(ids)]
    data["photos"] = ordered
    save(name, data)
    return data


# -- auto-tune ----------------------------------------------------------------------------------

def auto_tune(img) -> dict:
    """E-Ink settings for a photo, computed from the picture itself (no network)."""
    _I, _c, _e, ImageFilter, _o, ImageStat = _pil()
    small = img.copy()
    small.thumbnail((400, 400))
    gray = small.convert("L")
    hist = gray.histogram()
    total = sum(hist) or 1

    def pct(q):
        acc = 0
        for i, n in enumerate(hist):
            acc += n
            if acc >= q * total:
                return i
        return 255
    # levels from the 1st/99th percentiles, but gentle: a high-key photo keeps its mid-tones (the
    # black point never passes 60) and the stretch is at most ~2.3x (white >= black + MIN_SPAN), so
    # the noise in a dim photo is not amplified into blotches; gamma then lifts or lowers the mid-tones
    black = min(pct(0.01), 60)
    # white point never below WHITE_FLOOR: Atkinson already drops a quarter of the error, so a white
    # point taken from the 99th percentile (200-220 on many phone photos) blows faces and shirts out
    white = min(255, max(pct(0.997), black + MIN_SPAN, WHITE_FLOOR))
    span = max(1, white - black)
    # mid-tones measured on the centre of the picture (where the subject usually is), not the whole
    # photo: dark trees or a bright wall around the subject must not bleach or muddy the faces
    cw_, ch_ = gray.size
    centre = gray.crop((cw_ // 5, ch_ // 6, cw_ - cw_ // 5, ch_ - ch_ // 6)).histogram()
    ctotal, acc, cmed = sum(centre) or 1, 0, 128
    for i, n in enumerate(centre):
        acc += n
        if acc >= ctotal / 2:
            cmed = i
            break
    median = min(0.98, max(0.02, (cmed - black) / span))
    # mid-tones toward a slightly light 0.55 (1-bit dither reads darker than the photo); gamma lift
    # is capped (big lifts bleach skin) and dark photos get a shadow lift instead
    gamma = max(0.8, min(GAMMA_LIFT_MAX, math.log(median) / math.log(0.55)))
    dark_share = sum(hist[:max(1, black + 40)]) / total
    shadows = 25 if dark_share > 0.25 else (15 if dark_share > 0.12 else 0)
    std = ImageStat.Stat(gray).stddev[0]
    contrast = 20 if std < 45 else (10 if std < 60 else 0)
    # only true graphics (a logo or flat drawing: <= 32 colours) or pictures that are
    # already black and white skip dithering; every camera photo is dithered, however flat it is
    dark, light = sum(hist[:24]) / total, sum(hist[232:]) / total
    already_bw = dark > 0.02 and light > 0.2 and dark + light > 0.9     # a scan of text; not a snow scene
    graphic = small.convert("RGB").getcolors(32) is not None           # a logo; a photo has far more
    dither = "threshold" if (already_bw or graphic) else "atkinson"
    photo = dither != "threshold"
    # clarity (local contrast) separates subjects from backgrounds once the picture is 1-bit;
    # flatter photos get more of it
    clarity = (20 if std < 45 else 12) if photo else 0
    # sharpening turns fine texture (asphalt, leaves, stone) into salt-and-pepper noise once dithered
    return clean({"black": black, "white": white, "gamma": round(gamma, 2), "contrast": contrast,
                  "shadows": shadows if photo else 0, "clarity": clarity, "sharpen": 10 if photo else 0,
                  "dither": dither})


# -- framing ----------------------------------------------------------------------------------------
# Only Pillow ships (no ML): colour-based face finding proved unreliable (missed faces in shade, took
# beige walls and a gold visor for skin), so auto framing is deliberately predictable: the subject is
# the detailed + colourful region; the crop keeps its top in frame when it is taller than the screen
# (heads before feet) and never zooms on its own.  Photos then get a review (by Claude or by hand:
# click the crop centre, zoom in or out); the subject box is stored and the crop is worked out per
# screen shape at render time (E-Ink with or without a caption, the Pixel).

def find_subject(img, debug: bool = False) -> dict:
    _I, _c, _e, ImageFilter, _o, _s = _pil()
    small = img.convert("RGB")
    small.thumbnail((200, 200))
    w, h = small.size
    edges = small.convert("L").filter(ImageFilter.FIND_EDGES).filter(ImageFilter.GaussianBlur(3)).load()
    sat = small.convert("HSV").split()[1].filter(ImageFilter.GaussianBlur(3)).load()
    cols, rows = [0.0] * w, [0.0] * h
    for y in range(h):
        for x in range(w):
            v = edges[x, y] + 0.35 * sat[x, y]
            cols[x] += v
            rows[y] += v

    def spread(vals):
        total = sum(vals) or 1.0
        acc, lo, hi = 0.0, 0, len(vals)
        for i, v in enumerate(vals):
            acc += v
            if acc < total * 0.12:
                lo = i
            if acc <= total * 0.88:
                hi = i + 1
        return lo, max(hi, lo + 1)
    (x0, x1), (y0, y1) = spread(cols), spread(rows)
    return {"box": [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)],
            "kind": "detail", "count": 0}


def _subject_through(box, rotate: int, adj: dict):
    """Map a subject box (fractions of the upright original) through rotation and trims."""
    x0, y0, x1, y1 = box
    for _ in range((rotate // 90) % 4):               # clockwise quarter turns
        x0, y0, x1, y1 = 1 - y1, x0, 1 - y0, x1
    tl, tt, tr, tb = adj["trim_l"], adj["trim_t"], adj["trim_r"], adj["trim_b"]
    sw, sh = max(1e-3, 1 - tl - tr), max(1e-3, 1 - tt - tb)
    clip = lambda v: min(1.0, max(0.0, v))  # noqa: E731
    return clip((x0 - tl) / sw), clip((y0 - tt) / sh), clip((x1 - tl) / sw), clip((y1 - tt) / sh)


def frame_from_subject(width: int, height: int, box, kind: str, aspect: float) -> dict:
    """focus/zoom for a screen of ``aspect`` (w/h): centred on the subject box, pulled a little toward
    the photo's centre; when the box is taller than the window its top stays in frame (people: heads
    before feet).  Every photo fills the screen; tall ones are cropped in their upper-middle
    (PORTRAIT_FOCUS_Y).  Zooming in or out (bands) is a review decision."""
    W, H = float(width), float(height)
    bx0, by0, bx1, by1 = box[0] * W, box[1] * H, box[2] * W, box[3] * H
    zoom = 1.0                                         # fill: thin side bands looked worse than a crop
    cx = W / 2 + ((bx0 + bx1) / 2 - W / 2) * 0.5
    if H / W > 1.15 and aspect > 1:
        cy = PORTRAIT_FOCUS_Y * H                      # tall photo, wide screen: people's heads sit high
    else:
        cy = H / 2 + ((by0 + by1) / 2 - H / 2) * 0.5
    return {"focus_x": round(min(1.0, max(0.0, cx / W)), 4), "focus_y": round(min(1.0, max(0.0, cy / H)), 4),
            "zoom": zoom}


def frame_for(photo: dict, adj: dict, box_w: int, box_h: int) -> dict:
    """The framing actually used for a box: hand framing if any framing key was set by hand, else
    the subject framing for this shape, else the plain auto/default focus."""
    manual = {k: v for k, v in (photo.get("adjust") or {}).items() if k in FRAME_KEYS}
    subject = photo.get("subject")
    out = {k: adj[k] for k in FRAME_KEYS}
    if manual or not subject or adj["fit"] == "contain":
        return {**out, "auto": not manual}
    w, h = photo.get("size") or (box_w, box_h)
    if adj["rotate"] in (90, 270):
        w, h = h, w
    w, h = w * (1 - adj["trim_l"] - adj["trim_r"]), h * (1 - adj["trim_t"] - adj["trim_b"])
    box = _subject_through(subject["box"], adj["rotate"], adj)
    return {**frame_from_subject(max(1, round(w)), max(1, round(h)), box, subject.get("kind", "detail"),
                                 box_w / box_h), "auto": True}


# -- rendering ------------------------------------------------------------------------------------

def _frame(img, box_w: int, box_h: int, adj: dict, photo: dict | None = None, *, backdrop: str = "light"):
    """Rotate, trim, then crop/zoom to ``box_w`` x ``box_h`` around the framing; areas outside the
    photo (zoomed out, or fit=contain) get the pad: a soft blurred copy of the photo, or plain white/black."""
    Image, _c, ImageEnhance, ImageFilter, _o, _s = _pil()
    if adj["rotate"]:
        img = img.rotate(-adj["rotate"], expand=True)
    tl, tt, tr, tb = adj["trim_l"], adj["trim_t"], adj["trim_r"], adj["trim_b"]
    if tl or tt or tr or tb:
        img = img.crop((round(img.width * tl), round(img.height * tt),
                        round(img.width * (1 - tr)), round(img.height * (1 - tb))))
    target = box_w / box_h
    W, H = img.width, img.height
    cw0, ch0 = (W, W / target) if W / H < target else (H * target, H)
    if adj["fit"] == "contain":
        zoom, fx, fy = min(cw0 / W, ch0 / H), 0.5, 0.5          # the window holds the whole photo
    else:
        f = frame_for(photo or {}, adj, box_w, box_h)
        zoom, fx, fy = f["zoom"], f["focus_x"], f["focus_y"]
        if zoom < 1:                         # zoom-out is set for the E-Ink box: keep the same visible
            zoom = min(1.0, zoom * EINK_ASPECT / target)   # photo height on other shapes (the Pixel)
    cw, ch = cw0 / zoom, ch0 / zoom
    cx = W / 2 if cw >= W else min(max(fx * W, cw / 2), W - cw / 2)
    cy = H / 2 if ch >= H else min(max(fy * H, ch / 2), H - ch / 2)
    x0, y0 = cx - cw / 2, cy - ch / 2
    scale = box_w / cw
    if cw <= W + 0.5 and ch <= H + 0.5:
        return img.crop((round(x0), round(y0), round(x0 + cw), round(y0 + ch))).resize(
            (box_w, box_h), Image.Resampling.LANCZOS)
    pad = adj["pad"]
    if pad == "blur":
        bw, bh = (W, W / target) if W / H < target else (H * target, H)
        bg = img.crop((round((W - bw) / 2), round((H - bh) / 2), round((W + bw) / 2), round((H + bh) / 2)))
        bg = bg.resize((max(1, box_w // 8), max(1, box_h // 8))).filter(ImageFilter.GaussianBlur(2))
        bg = bg.resize((box_w, box_h), Image.Resampling.BILINEAR)
        tint = (255, 255, 255) if backdrop == "light" else (0, 0, 0)
        out = Image.blend(bg, Image.new("RGB", (box_w, box_h), tint), 0.45)
    else:
        out = Image.new("RGB", (box_w, box_h), (255, 255, 255) if pad == "white" else (0, 0, 0))
    ix0, iy0, ix1, iy1 = max(0.0, x0), max(0.0, y0), min(float(W), x0 + cw), min(float(H), y0 + ch)
    part = img.crop((round(ix0), round(iy0), round(ix1), round(iy1)))
    size = (max(1, round((ix1 - ix0) * scale)), max(1, round((iy1 - iy0) * scale)))
    out.paste(part.resize(size, Image.Resampling.LANCZOS), (round((ix0 - x0) * scale), round((iy0 - y0) * scale)))
    return out


def tone(gray, adj: dict):
    """Levels, gamma, brightness/contrast, shadow lift and sharpening on an 'L' image."""
    _I, _c, ImageEnhance, ImageFilter, _o, _s = _pil()
    b, w, g = adj["black"], adj["white"], adj["gamma"]
    span = max(1, w - b)
    lift = adj["shadows"] / 100.0
    lut = []
    for i in range(256):
        x = min(1.0, max(0.0, (i - b) / span))
        x = x ** (1.0 / g)
        x = x + lift * (1 - x) * (1 - x) * x * 2.0       # raise the darks, keep black and white
        lut.append(max(0, min(255, round(x * 255))))
    gray = gray.point(lut)
    if adj["brightness"]:
        gray = ImageEnhance.Brightness(gray).enhance(1 + adj["brightness"] / 100.0)
    if adj["contrast"]:
        gray = ImageEnhance.Contrast(gray).enhance(1 + adj["contrast"] / 100.0)
    if adj["clarity"]:
        gray = gray.filter(ImageFilter.UnsharpMask(radius=max(gray.size) / 32, percent=int(adj["clarity"] * 1.6),
                                                   threshold=0))
    if adj["sharpen"]:
        gray = gray.filter(ImageFilter.UnsharpMask(radius=1.6, percent=int(adj["sharpen"] * 2), threshold=2))
    return gray


BAYER8 = [[0, 32, 8, 40, 2, 34, 10, 42], [48, 16, 56, 24, 50, 18, 58, 26], [12, 44, 4, 36, 14, 46, 6, 38],
          [60, 28, 52, 20, 62, 30, 54, 22], [3, 35, 11, 43, 1, 33, 9, 41], [51, 19, 59, 27, 49, 17, 57, 25],
          [15, 47, 7, 39, 13, 45, 5, 37], [63, 31, 55, 23, 61, 29, 53, 21]]


_JITTER: dict[int, bytes] = {}
JITTER = 18


def _jitter(n: int) -> bytes:
    if n not in _JITTER:
        rnd = random.Random(0x5EED)
        _JITTER[n] = bytes(128 + rnd.randint(-JITTER, JITTER) for _ in range(n))
    return _JITTER[n]


def dither(gray, adj: dict):
    """'L' -> '1' with the chosen method."""
    Image, ImageChops, _e, _f, ImageOps, _s = _pil()
    method = adj["dither"]
    if adj["invert"]:
        gray = ImageOps.invert(gray)
    if method == "threshold":
        t = adj["threshold"]
        return gray.point(lambda v: 255 if v >= t else 0).convert("1", dither=Image.Dither.NONE)
    if method == "floyd":
        return gray.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
    if method == "ordered":
        tile = Image.new("L", (8, 8))
        tile.putdata([round((v + 0.5) * 4) for row in BAYER8 for v in row])
        thresh = Image.new("L", gray.size)
        for y in range(0, gray.height, 8):
            for x in range(0, gray.width, 8):
                thresh.paste(tile, (x, y))
        return ImageChops.subtract(gray, thresh, 1, 128).point(lambda v: 255 if v >= 128 else 0).convert(
            "1", dither=Image.Dither.NONE)
    # Atkinson: diffuses 3/4 of the error, keeping highlights clean (good on paper-white E-Ink)
    # with a small fixed (seeded) jitter on the threshold: plain Atkinson settles into regular dot
    # rows in flat areas (cheeks, sky) that read as a grid; the jitter turns them into even grain,
    # and being seeded, the same photo always gives the same frame
    w, h = gray.size
    px = list(gray.getdata())
    buf = [float(v) for v in px]
    out = bytearray(w * h)
    jitter = _jitter(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            i = row + x
            old = buf[i]
            new = 255 if old >= jitter[i] else 0
            out[i] = new
            err = (old - new) / 8.0
            if err:
                if x + 1 < w:
                    buf[i + 1] += err
                if x + 2 < w:
                    buf[i + 2] += err
                if y + 1 < h:
                    j = i + w
                    if x > 0:
                        buf[j - 1] += err
                    buf[j] += err
                    if x + 1 < w:
                        buf[j + 1] += err
                    if y + 2 < h:
                        buf[j + w] += err
    img = Image.frombytes("L", (w, h), bytes(out))
    return img.convert("1", dither=Image.Dither.NONE)


def render_eink(name: str, photo: dict, *, caption: str = "", adjust: dict | None = None,
                fonts=None):
    """The exact 648x480 black-and-white frame for one photo ('RGB' image of pure black/white)."""
    Image = _pil()[0]
    adj = effective({**photo, "adjust": {**(photo.get("adjust") or {}), **(adjust or {})}})
    box_h = EINK_H - STATUS_H - (CAPTION_H if caption else 0)
    src = _open(album_dir(name) / photo["file"])
    framed_photo = {**photo, "adjust": {**(photo.get("adjust") or {}), **(adjust or {})}}
    pic = dither(tone(_frame(src, EINK_W, box_h, adj, framed_photo).convert("L"), adj), adj)
    frame = Image.new("RGB", (EINK_W, EINK_H), (255, 255, 255))
    frame.paste(pic.convert("RGB"), (0, STATUS_H))
    if caption and fonts is not None:
        from PIL import ImageDraw  # noqa: PLC0415
        draw = ImageDraw.Draw(frame)
        font = fonts(20)
        text = caption
        while text and draw.textlength(text, font=font) > EINK_W - 24:
            text = text[:-2] + "…"
        draw.text((EINK_W // 2, EINK_H - CAPTION_H // 2), text, fill="black", font=font, anchor="mm")
    return frame


def pixel_image(photo_img, adj: dict, photo: dict | None = None):
    """64x54 colour version for the LED matrix: cropped like the E-Ink frame, a little punchier."""
    _I, _c, ImageEnhance, _f, _o, _s = _pil()
    adj = {**adj, "pad": "black" if adj["pad"] == "black" else "blur"}   # LEDs: no glaring white bars
    img = _frame(photo_img, PIXEL_W, PIXEL_H, adj, photo, backdrop="dark")
    black, white = adj.get("black", 0), max(adj.get("black", 0) + 1, adj.get("white", 255))
    inv_gamma = 1.0 / max(1.0, float(adj.get("gamma", 1.0)))   # LEDs: lift dark mid-tones, never darken
    curve = [round(255 * min(1.0, max(0.0, (v - black) / (white - black))) ** inv_gamma) for v in range(256)]
    # the photo's own levels + mid-tones on brightness only: each pixel is scaled as a whole, so
    # near-black areas get brighter without picking up a colour cast
    luma = img.convert("L").getdata()
    out = []
    for (r, g, b), y in zip(img.getdata(), luma):
        f = curve[y] / y if y else 0.0
        out.append((min(255, round(r * f)), min(255, round(g * f)), min(255, round(b * f))))
    img.putdata(out)
    img = ImageEnhance.Color(img).enhance(1.15)
    return ImageEnhance.Contrast(img).enhance(1.1)


def _write_pixel(d: Path, photo: dict, img) -> None:
    try:
        if img is None:
            img = _open(d / photo["file"])
        out = d / ".chaotic/pixel" / f"{photo['id']}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        pixel_image(img, effective(photo), photo).save(out)
    except (AlbumError, OSError):
        pass


# -- folder browser (album manager in Gaming Mode: no file dialogs there) --------------------------

def browse_roots() -> list[dict]:
    """Where photos usually are: Pictures, Downloads, Desktop, and SD cards / USB drives."""
    home = paths.home_override() or Path.home()
    roots = [("Pictures", paths.pictures_dir()), ("Downloads", home / "Downloads"), ("Desktop", home / "Desktop")]
    media = Path("/run/media") / (os.environ.get("USER") or home.name)
    if media.is_dir():
        roots += [(f"Drive: {d.name}", d) for d in sorted(media.iterdir()) if d.is_dir()]
    return [{"name": n, "path": str(p)} for n, p in roots if p.is_dir()]


def _under_roots(target: Path) -> bool:
    try:
        real = target.resolve()
    except OSError:
        return False
    return any(real == Path(r["path"]).resolve() or Path(r["path"]).resolve() in real.parents
               for r in browse_roots())


def browse(path: str | None) -> dict:
    """One folder: sub-folders (with their photo counts) and photos; only inside browse_roots()."""
    if not path:
        return {"path": None, "parent": None, "dirs": [dict(r, images=None) for r in browse_roots()], "files": []}
    d = Path(path)
    if not d.is_dir() or not _under_roots(d):
        raise AlbumError("that folder can't be browsed here")
    root_paths = {str(Path(r["path"])) for r in browse_roots()}
    albums_root = str(root())
    dirs, files = [], []
    try:
        entries = sorted(d.iterdir(), key=lambda e: e.name.lower())
    except OSError as error:
        raise AlbumError(f"cannot open {d.name}: {error}") from error
    for e in entries:
        if e.name.startswith("."):
            continue
        if e.is_dir() and str(e) != albums_root:
            try:
                count = sum(1 for f in e.iterdir() if f.suffix.lower() in SUPPORTED)
            except OSError:
                count = 0
            dirs.append({"name": e.name, "path": str(e), "images": count})
        elif e.is_file() and e.suffix.lower() in SUPPORTED + (".heic", ".heif"):
            files.append({"name": e.name, "path": str(e)})
    return {"path": str(d), "parent": None if str(d) in root_paths else str(d.parent),
            "dirs": dirs[:400], "files": files[:600], "more": len(files) > 600}


def browse_thumb(path: str, size: int = 240) -> bytes:
    f = Path(path)
    if not f.is_file() or f.suffix.lower() not in SUPPORTED or not _under_roots(f):
        raise AlbumError("not a photo here")
    import io  # noqa: PLC0415
    img = _open(f)
    img.thumbnail((size, size))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


# -- slideshow ------------------------------------------------------------------------------------

def visible(data: dict) -> list[dict]:
    return [p for p in data["photos"] if not p.get("hidden")]


def pick(data: dict, now: float) -> tuple[dict | None, int]:
    """The photo for wall-clock time ``now``: one slot per interval; shuffle = a fixed random
    order per album and day, so it's stable between renders and never needs saved state."""
    photos = visible(data)
    if not photos:
        return None, 0
    interval = max(60, int(data["settings"].get("interval_sec") or 300))
    slot = int(now // interval)
    order = list(range(len(photos)))
    if data["settings"].get("order") == "shuffle":
        random.Random(f"{data.get('name')}-{int(now // 86400)}").shuffle(order)
    i = order[slot % len(photos)]
    return photos[i], i


def caption_for(data: dict, photo: dict) -> str:
    mode = data["settings"].get("caption", "none")
    if mode == "caption":
        return photo.get("caption") or ""
    if mode == "date":
        return photo.get("taken") or ""
    if mode == "album":
        return data.get("name") or ""
    return ""
