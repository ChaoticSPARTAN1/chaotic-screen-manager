# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Add/remove the "Chaotic E-Ink" non-Steam shortcut (opens the Chaotic menu) in Steam's
binary ``shortcuts.vdf``.  Reached through ``chaotic-eink steam-shortcut …`` only.

Safety: the file is parsed and re-serialized and must round-trip byte-for-byte before
anything is written; a timestamped backup precedes every write; ``--dry-run`` and
``--vdf PATH`` (scratch copy) never stop Steam.  The real run needs the
user's OK and Desktop Mode: it refuses inside a gamescope Gaming
Mode session (``steam -shutdown`` would end the session), and it restarts Steam only
when Steam was running before (through the unit it was running under).  ``uninstall``
also removes the grid art and the ``game_exclude_appids`` entry it added.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import struct
import subprocess
import time
import zlib
from pathlib import Path
from typing import Any

from .. import config as config_mod, paths, sysd

APP_NAME = "Chaotic E-Ink"
LAUNCH_OPTIONS = "--menu"
STEAM_UNIT = "app-steam@autostart.service"   # Desktop Mode (KDE) Steam unit
GAMESCOPE_UNITS = ("gamescope-session.service", "gamescope-session.target")


class VdfError(ValueError):
    pass


# -- binary VDF ----------------------------------------------------------------------------

def _read_cstring(data: bytes, pos: int) -> tuple[str, int]:
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("utf-8", "surrogateescape"), end + 1


def _parse_map(data: bytes, pos: int) -> tuple[list, int]:
    items: list = []
    while True:
        kind = data[pos]
        pos += 1
        if kind == 0x08:
            return items, pos
        key, pos = _read_cstring(data, pos)
        if kind == 0x00:
            value, pos = _parse_map(data, pos)
        elif kind == 0x01:
            value, pos = _read_cstring(data, pos)
        elif kind == 0x02:
            value = struct.unpack_from("<i", data, pos)[0]
            pos += 4
        elif kind == 0x07:
            value = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        else:
            raise VdfError(f"unsupported VDF type 0x{kind:02x} at {pos - 1}")
        items.append((kind, key, value))


def parse(data: bytes) -> list:
    items, pos = _parse_map(data, 0)
    if pos != len(data):
        raise VdfError("trailing bytes after the root map")
    return items


def serialize(items: list) -> bytes:
    out = bytearray()
    for kind, key, value in items:
        out.append(kind)
        out += key.encode("utf-8", "surrogateescape") + b"\x00"
        if kind == 0x00:
            out += serialize(value)
        elif kind == 0x01:
            out += value.encode("utf-8", "surrogateescape") + b"\x00"
        elif kind == 0x02:
            out += struct.pack("<i", value)
        elif kind == 0x07:
            out += struct.pack("<Q", value)
    out.append(0x08)
    return bytes(out)


def _get(items: list, key: str):
    for kind, k, value in items:
        if k.lower() == key.lower():
            return value
    return None


def shortcut_appid(exe: str, name: str) -> int:
    """Unsigned 32-bit id Steam derives for a non-Steam shortcut."""
    return (zlib.crc32((exe + name).encode("utf-8")) & 0xFFFFFFFF) | 0x80000000


def _signed(value: int) -> int:
    return value - (1 << 32) if value & 0x80000000 else value


def exe_path() -> str:
    return f'"{paths.wrapper_path("chaotic-eink-app")}"'


def build_entry(index: int) -> list:
    exe = exe_path()
    appid = shortcut_appid(exe, APP_NAME)
    icon = str(paths.icons_dir() / "256x256/apps/chaotic-eink.png")
    return [
        (0x02, "appid", _signed(appid)), (0x01, "AppName", APP_NAME), (0x01, "Exe", exe),
        (0x01, "StartDir", f'"{paths.bin_dir()}"'), (0x01, "icon", icon), (0x01, "ShortcutPath", ""),
        (0x01, "LaunchOptions", LAUNCH_OPTIONS), (0x02, "IsHidden", 0), (0x02, "AllowDesktopConfig", 1),
        (0x02, "AllowOverlay", 1), (0x02, "OpenVR", 0), (0x02, "Devkit", 0), (0x01, "DevkitGameID", ""),
        (0x02, "DevkitOverrideAppID", 0), (0x02, "LastPlayTime", 0), (0x01, "FlatpakAppID", ""),
        (0x00, "tags", []),
    ]


def _shortcuts(items: list) -> list:
    root = _get(items, "shortcuts")
    if root is None:
        raise VdfError("no 'shortcuts' map at the root")
    return root


def _is_ours(entry: list) -> bool:
    return _get(entry, "Exe") == exe_path() or (_get(entry, "AppName") == APP_NAME and
                                                 str(_get(entry, "Exe") or "").endswith('chaotic-eink-app"'))


def steam_home() -> Path:
    """The home whose Steam install is edited: the scratch prefix in scratch mode, so a
    test or dry-run process can never find (or rewrite) the real ``shortcuts.vdf``."""
    return paths.home_override() or Path.home()


def find_vdf() -> Path | None:
    candidates = sorted(steam_home().glob(".local/share/Steam/userdata/*/config/shortcuts.vdf"),
                        key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def plan(vdf: Path, *, install: bool) -> dict:
    original = vdf.read_bytes() if vdf.exists() else b"\x00shortcuts\x00\x08\x08"
    items = parse(original)
    roundtrip = serialize(items) == original
    if not roundtrip:
        raise VdfError("shortcuts.vdf does not round-trip byte-for-byte; refusing to edit it")
    shortcuts = _shortcuts(items)
    ours = [e for _k, _key, e in shortcuts if _is_ours(e)]
    if install and not ours:
        index = max([int(k) for _t, k, _v in shortcuts if k.isdigit()] + [-1]) + 1
        shortcuts.append((0x00, str(index), build_entry(index)))
    elif not install and ours:
        kept = [(t, k, v) for t, k, v in shortcuts if not _is_ours(v)]
        shortcuts[:] = [(t, str(i), v) for i, (t, _k, v) in enumerate(kept)]
    new = serialize(items)
    appid = shortcut_appid(exe_path(), APP_NAME)
    return {"vdf": str(vdf), "roundtrip_identical": roundtrip, "changed": new != original,
            "already_present": bool(ours), "appid": appid, "appid_signed": _signed(appid),
            "entry": {k: v for _t, k, v in build_entry(0) if k != "tags"}, "_new": new}


def grid_dir(vdf: Path) -> Path:
    return vdf.parent / "grid"


GRID_BG = "#f2f0e8"
# suffix -> (width, height, icon fraction of the short side, opaque background)
GRID_ART = {"p": (600, 900, 0.8, True), "": (920, 430, 0.8, True), "_hero": (1920, 620, 0.7, True),
            "_logo": (512, 512, 1.0, False), "_icon": (256, 256, 1.0, True)}


def grid_art_names(appid: int) -> list[str]:
    return [f"{appid}{suffix}.png" for suffix in GRID_ART]


def grid_art_command(svg: Path, out: Path, w: int, h: int, fraction: float, opaque: bool) -> list[str]:
    """rsvg-convert renders the square icon centred on a true ``w`` x ``h`` page."""
    side = int(min(w, h) * fraction)
    command = ["rsvg-convert", "--page-width", str(w), "--page-height", str(h), "-w", str(side), "-h", str(side),
               "--left", str((w - side) // 2), "--top", str((h - side) // 2)]
    if opaque:
        command += ["-b", GRID_BG]
    return command + [str(svg), "-o", str(out)]


def write_grid_art(vdf: Path, appid: int) -> list[str]:
    svg = paths.templates_dir() / "chaotic-eink.svg"
    if not svg.exists() or not shutil.which("rsvg-convert"):
        return []
    out = []
    target = grid_dir(vdf)
    target.mkdir(parents=True, exist_ok=True)
    for suffix, (w, h, fraction, opaque) in GRID_ART.items():
        path = target / f"{appid}{suffix}.png"
        proc = subprocess.run(grid_art_command(svg, path, w, h, fraction, opaque),
                              check=False, capture_output=True, timeout=30)
        if proc.returncode == 0:
            out.append(path.name)
    return out


def remove_grid_art(vdf: Path, appid: int) -> list[str]:
    removed = []
    for name in grid_art_names(appid):
        path = grid_dir(vdf) / name
        if path.exists():
            path.unlink()
            removed.append(name)
    return removed


def steam_running() -> bool:
    return subprocess.run(["pgrep", "-x", "steam"], capture_output=True).returncode == 0


def _user_unit_active(unit: str) -> bool:
    try:
        out = sysd.systemctl("is-active", unit, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return out == "active"


def gaming_mode_active() -> bool:
    """True inside a gamescope Gaming Mode session, where `steam -shutdown` ends the session."""
    return (any(_user_unit_active(unit) for unit in GAMESCOPE_UNITS)
            or os.environ.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope")


def may_touch_real_steam() -> bool:
    """Never stop/start the real Steam client from a scratch or dry-run process (rule: a scratch HOME makes Steam bootstrap a 3 GB copy of itself).  The override
    is the same one that unlocks real systemd units (``CHAOTIC_EINK_ALLOW_REAL_SYSTEMD=1``)."""
    return not sysd.scratch_mode() or os.environ.get(sysd.ALLOW_ENV, "").strip() == "1"


def stop_steam(timeout: float = 60) -> None:
    subprocess.run(["steam", "-shutdown"], capture_output=True, timeout=30, check=False)
    deadline = time.monotonic() + timeout
    while steam_running() and time.monotonic() < deadline:
        time.sleep(1)
    if steam_running():
        raise RuntimeError("Steam did not stop; nothing changed")


def restart_steam(how: str) -> None:
    """Bring Steam back the way it was running before (``how`` from ``apply``)."""
    if how == "unit":
        try:
            sysd.systemctl("start", STEAM_UNIT, timeout=30)
        except (OSError, subprocess.SubprocessError, sysd.RealSystemdRefused):
            pass
    elif how == "process" and shutil.which("steam"):
        subprocess.Popen(["steam"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


def _sync_exclude(appid: int, *, add: bool) -> bool:
    excluded = set(map(str, config_mod.load().get("game_exclude_appids") or []))
    wanted = excluded | {str(appid)} if add else excluded - {str(appid)}
    if wanted == excluded:
        return False
    config_mod.update({"game_exclude_appids": sorted(wanted)})
    return True


def apply(*, install: bool, vdf: Path | None, dry_run: bool) -> dict:
    # an explicit --vdf (scratch copy) or a scratch/dry-run process never stops or starts Steam
    scratch = vdf is not None or not may_touch_real_steam()
    vdf = vdf or find_vdf()
    if vdf is None:
        raise VdfError("no Steam shortcuts.vdf found")
    result = plan(vdf, install=install)
    new = result.pop("_new")
    appid = result["appid"]
    if not install:
        leftovers = [n for n in grid_art_names(appid) if (grid_dir(vdf) / n).exists()]
        excluded = str(appid) in set(map(str, config_mod.load().get("game_exclude_appids") or []))
        result["cleanup"] = {"grid_art": leftovers, "exclude_appid": excluded}
    if dry_run:
        result["written"] = False
        return result
    if not result["changed"]:
        result["written"] = False
        if not install:
            result["grid_art_removed"] = remove_grid_art(vdf, appid)
            result["exclude_appid_removed"] = _sync_exclude(appid, add=False)
        return result
    restart = "none"
    if not scratch:
        if gaming_mode_active():
            raise RuntimeError("Gaming Mode (gamescope-session) is active: stopping Steam there ends the session. "
                               "Switch to Desktop Mode and run this again, or add the shortcut by hand "
                               "(docs/OPERATIONS.md).")
        if steam_running():
            restart = "unit" if _user_unit_active(STEAM_UNIT) else "process"
            stop_steam()
    result["steam_restart"] = restart
    try:
        if vdf.exists():
            stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            result["backup"] = str(vdf.with_name(f"{vdf.name}.chaotic-eink-bak-{stamp}"))
            shutil.copy2(vdf, result["backup"])
        tmp = vdf.with_name(f".{vdf.name}.chaotic-eink-tmp")
        tmp.write_bytes(new)
        parse(tmp.read_bytes())
        os.replace(tmp, vdf)
        result["written"] = True
        if install:
            result["grid_art"] = write_grid_art(vdf, appid)
            _sync_exclude(appid, add=True)
        else:
            result["grid_art_removed"] = remove_grid_art(vdf, appid)
            result["exclude_appid_removed"] = _sync_exclude(appid, add=False)
    finally:
        restart_steam(restart)   # only if Steam was running before; never starts it otherwise
    return result


def status(vdf: Path | None = None) -> dict:
    vdf = vdf or find_vdf()
    if vdf is None or not vdf.exists():
        return {"installed": False, "vdf": str(vdf) if vdf else None}
    items = parse(vdf.read_bytes())
    ours = [e for _t, _k, e in _shortcuts(items) if _is_ours(e)]
    return {"installed": bool(ours), "vdf": str(vdf), "appid": shortcut_appid(exe_path(), APP_NAME),
            "launch_options": _get(ours[0], "LaunchOptions") if ours else None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chaotic-eink steam-shortcut")
    parser.add_argument("action", choices=("install", "uninstall", "status"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--vdf")
    args = parser.parse_args(argv)
    vdf = Path(args.vdf) if args.vdf else None
    result = status(vdf) if args.action == "status" else apply(install=args.action == "install", vdf=vdf,
                                                                dry_run=args.dry_run)
    print(json.dumps(result, indent=1, default=str))
    return 0
