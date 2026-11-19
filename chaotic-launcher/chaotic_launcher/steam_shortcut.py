# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Add/remove the one "Chaotic Screen Manager" non-Steam shortcut (Gaming Mode / Steam library) with its grid art.

    chaotic-launcher steam-shortcut install|uninstall|status [--dry-run] [--steam-root DIR]

Safety (same rules as the E-Ink and Pixel shortcut tools):
* shortcuts.vdf is parsed and must re-serialise byte-for-byte before anything is written; a
  timestamped backup precedes every write and the new file is written atomically;
* Steam keeps shortcuts.vdf in memory and rewrites it on exit, so a real run stops Steam
  (``steam -shutdown``), edits, and starts it again the way it was running (its user unit);
* it refuses while a game runs and inside a gamescope Gaming Mode session (stopping Steam there
  ends the session) -- run it from Desktop Mode;
* ``--steam-root`` (a scratch copy) and ``--dry-run`` never touch the running Steam, and a process
  whose ``$HOME`` is not the real user's home refuses the real Steam root (rule: never touch the real Steam from a scratch HOME);
* the shortcut's app id is added to the E-Ink app's ``game_exclude_appids`` (through its own CLI)
  so the E-Ink "now playing" never shows the launcher as a game.  The Pixel needs no entry: the
  launcher strips Steam's app ids from the apps it opens and Pixel ignores python processes.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import pwd
import shutil
import struct
import subprocess
import time
import zlib
from pathlib import Path

from . import art

APP_NAME = "Chaotic Screen Manager"
OLD_NAMES = ("Chaotic",)          # earlier installs; install renames them in place
# The app id stays derived from the first name, so a rename keeps the grid art, the E-Ink
# exclusion and whatever Steam keys on the id (collections, play time).
APPID_NAME = "Chaotic"
STEAM_UNIT = "app-steam@autostart.service"
GAMESCOPE_UNITS = ("gamescope-session.service", "gamescope-session.target")


class ShortcutError(RuntimeError):
    pass


# -- binary VDF -----------------------------------------------------------------------------

def _cstr(data: bytes, pos: int) -> tuple[str, int]:
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("utf-8", "surrogateescape"), end + 1


def _parse_map(data: bytes, pos: int) -> tuple[list, int]:
    items: list = []
    while True:
        kind = data[pos]
        pos += 1
        if kind == 0x08:
            return items, pos
        key, pos = _cstr(data, pos)
        if kind == 0x00:
            value, pos = _parse_map(data, pos)
        elif kind == 0x01:
            value, pos = _cstr(data, pos)
        elif kind == 0x02:
            value = struct.unpack_from("<i", data, pos)[0]
            pos += 4
        elif kind == 0x07:
            value = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        else:
            raise ShortcutError(f"unsupported VDF type 0x{kind:02x} at byte {pos - 1}")
        items.append((kind, key, value))


def parse(data: bytes) -> list:
    items, pos = _parse_map(data, 0)
    if pos != len(data):
        raise ShortcutError("trailing bytes after the root map")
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
    for _kind, k, value in items:
        if k.lower() == key.lower():
            return value
    return None


EMPTY = b"\x00shortcuts\x00\x08\x08"


# -- the entry ------------------------------------------------------------------------------

def shortcut_appid(exe_quoted: str, name: str = APPID_NAME) -> int:
    """Unsigned 32-bit id Steam derives for a non-Steam shortcut: crc32(exe + name) | 0x80000000."""
    return (zlib.crc32((exe_quoted + name).encode("utf-8")) & 0xFFFFFFFF) | 0x80000000


def _signed(value: int) -> int:
    return value - (1 << 32) if value & 0x80000000 else value


class Layout:
    """Where things live for one home (the real one, or a scratch prefix in tests)."""

    def __init__(self, home: Path):
        self.home = home
        self.bin_dir = home / ".local/bin"
        self.exe = self.bin_dir / "chaotic-launcher"
        self.icon = home / ".local/share/icons/hicolor/256x256/apps/chaotic.png"

    @property
    def exe_quoted(self) -> str:
        return f'"{self.exe}"'

    @property
    def appid(self) -> int:
        return shortcut_appid(self.exe_quoted)

    def entry(self) -> list:
        return [
            (0x02, "appid", _signed(self.appid)), (0x01, "AppName", APP_NAME), (0x01, "Exe", self.exe_quoted),
            (0x01, "StartDir", f'"{self.bin_dir}"'), (0x01, "icon", str(self.icon)), (0x01, "ShortcutPath", ""),
            (0x01, "LaunchOptions", ""), (0x02, "IsHidden", 0), (0x02, "AllowDesktopConfig", 1),
            (0x02, "AllowOverlay", 1), (0x02, "OpenVR", 0), (0x02, "Devkit", 0), (0x01, "DevkitGameID", ""),
            (0x02, "DevkitOverrideAppID", 0), (0x02, "LastPlayTime", 0), (0x01, "FlatpakAppID", ""),
            (0x00, "tags", []),
        ]

    def is_ours(self, entry: list) -> bool:
        return _get(entry, "Exe") == self.exe_quoted or (
            _get(entry, "AppName") in (APP_NAME, *OLD_NAMES)
            and str(_get(entry, "Exe") or "").endswith('chaotic-launcher"'))


def _shortcuts(items: list) -> list:
    root = _get(items, "shortcuts")
    if root is None:
        raise ShortcutError("shortcuts.vdf has no 'shortcuts' map")
    return root


def plan(original: bytes | None, layout: Layout, *, install: bool) -> tuple[bytes, dict]:
    raw = EMPTY if original is None else original
    items = parse(raw)
    if serialize(items) != raw:
        raise ShortcutError("shortcuts.vdf does not re-serialise byte-for-byte; refusing to edit it")
    sc = _shortcuts(items)
    ours = [v for _t, _k, v in sc if layout.is_ours(v)]
    if install and not ours:
        index = max([int(k) for _t, k, _v in sc if k.isdigit()] + [-1]) + 1
        sc.append((0x00, str(index), layout.entry()))
    elif install:
        for entry in ours:                                   # rename an older install in place
            for i, (kind, key, value) in enumerate(entry):
                if key.lower() == "appname" and value != APP_NAME:
                    entry[i] = (kind, key, APP_NAME)
    elif not install and ours:
        kept = [(t, k, v) for t, k, v in sc if not layout.is_ours(v)]
        sc[:] = [(t, str(i), v) for i, (t, _k, v) in enumerate(kept)]   # Steam numbers entries 0..n-1
    new = serialize(items)
    return new, {"changed": new != raw, "already_present": bool(ours)}


# -- Steam ----------------------------------------------------------------------------------

def real_home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def find_vdfs(steam_root: Path) -> list[Path]:
    """One shortcuts.vdf per Steam user config dir (existing or to be created)."""
    return [cfg / "shortcuts.vdf" for cfg in sorted((steam_root / "userdata").glob("*/config")) if cfg.is_dir()]


def _run(argv: list[str], timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def steam_running() -> bool:
    return _run(["pgrep", "-x", "steam"]).returncode == 0


def unit_active(unit: str) -> bool:
    return _run(["systemctl", "--user", "is-active", unit], timeout=10).stdout.strip() == "active"


def gaming_mode_active() -> bool:
    return (any(unit_active(u) for u in GAMESCOPE_UNITS)
            or os.environ.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope")


def _is_background_service(pid: str) -> bool:
    """A process in its own systemd ``.service`` (e.g. a game's dedicated server) is not a game
    Steam is driving: restarting Steam leaves it alone.  Apps opened from the desktop run in
    ``.scope`` units and still count."""
    try:
        cgroup = Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return False
    unit = cgroup.strip().rsplit("/", 1)[-1]
    return unit.endswith(".service") and not unit.startswith("app-steam")


def running_games(own_appid: int) -> list[str]:
    """App ids Steam is running right now (its reaper command line), ours excluded."""
    out = _run(["pgrep", "-a", "-f", "SteamLaunch AppId="]).stdout
    ids = []
    for line in out.splitlines():
        if "pgrep" in line:
            continue
        part = line.split("SteamLaunch AppId=", 1)[-1].split()[0] if "SteamLaunch AppId=" in line else ""
        if part.isdigit() and int(part) != own_appid and part != "0":
            ids.append(part)
    # games started outside Steam (an AppImage in a library folder) still use the controller
    for line in _run(["pgrep", "-a", "-f", "steamapps/common/"]).stdout.splitlines():
        if "pgrep" in line or "SteamLaunch" in line or _is_background_service(line.split()[0]):
            continue
        name = line.split("steamapps/common/", 1)[1].split("/", 1)[0]
        if name and name not in ids:
            ids.append(name)
    return ids


def unit_state(unit: str) -> str:
    return _run(["systemctl", "--user", "is-active", unit], timeout=10).stdout.strip()


def wait_unit_stopped(unit: str, timeout: float = 20) -> bool:
    """The steam process exits about a second before its unit finishes stopping; a start sent in
    that window is a no-op (seen live 2026-11-15), so wait for the unit itself."""
    deadline = time.monotonic() + timeout
    while unit_state(unit) in ("active", "deactivating", "reloading") and time.monotonic() < deadline:
        time.sleep(0.5)
    return unit_state(unit) not in ("active", "deactivating", "reloading")


def stop_steam(timeout: float = 60, *, unit: bool = False) -> None:
    _run(["steam", "-shutdown"])
    deadline = time.monotonic() + timeout
    while steam_running() and time.monotonic() < deadline:
        time.sleep(1)
    if steam_running():
        raise ShortcutError("Steam did not stop within 60 s; nothing was changed")
    if unit:
        wait_unit_stopped(STEAM_UNIT)


def start_steam(how: str, *, verify_sec: float = 45) -> str:
    """Start Steam the way it ran before and confirm it is really back (one retry)."""
    if how == "unit":
        notes = []
        for attempt in (1, 2):
            wait_unit_stopped(STEAM_UNIT)
            r = _run(["systemctl", "--user", "start", STEAM_UNIT])
            if r.returncode != 0:
                notes.append(f"start {attempt} failed: {r.stderr.strip()}")
                continue
            deadline = time.monotonic() + verify_sec
            while time.monotonic() < deadline:
                if unit_state(STEAM_UNIT) == "active" and steam_running():
                    return "started unit" + (f" ({'; '.join(notes)})" if notes else "")
                time.sleep(1)
            notes.append(f"start {attempt}: Steam not running after {verify_sec:g} s")
        return "STEAM NOT RUNNING: " + "; ".join(notes) + f" -- run: systemctl --user start {STEAM_UNIT}"
    if how == "process" and shutil.which("steam"):
        subprocess.Popen(["steam"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return "started steam"
    return "not started (was not running)"


# -- art + exclusion --------------------------------------------------------------------------

def write_art(grid: Path, appid: int) -> list[str]:
    tool = shutil.which("rsvg-convert")
    if not tool:
        return []
    grid.mkdir(parents=True, exist_ok=True)
    made = []
    for suffix, (w, h, svg) in art.render_all().items():
        out = grid / f"{appid}{suffix}.png"
        r = subprocess.run([tool, "-w", str(w), "-h", str(h), "-o", str(out)], input=svg.encode(),
                           capture_output=True, timeout=30, check=False)
        if r.returncode == 0:
            made.append(out.name)
    return made


def art_names(appid: int) -> list[str]:
    return [f"{appid}{suffix}.png" for suffix in art.SIZES]


def remove_art(grid: Path, appid: int) -> list[str]:
    removed = []
    for name in art_names(appid):
        if (grid / name).exists():
            (grid / name).unlink()
            removed.append(name)
    return removed


def _eink_cli(home: Path) -> Path | None:
    cli = home / ".local/bin/chaotic-eink"
    return cli if os.access(cli, os.X_OK) else None


def sync_eink_exclude(home: Path, appid: int, *, add: bool, dry_run: bool) -> str:
    cli = _eink_cli(home)
    if cli is None:
        return "E-Ink app not installed: nothing to exclude"
    r = _run([str(cli), "config", "get"])
    try:
        current = [str(x) for x in (json.loads(r.stdout or "{}").get("game_exclude_appids") or [])]
    except ValueError:
        return "E-Ink config unreadable: exclusion skipped"
    present = str(appid) in current
    if present == add:
        return "E-Ink exclusion already " + ("present" if add else "absent")
    wanted = sorted(set(current) | {str(appid)}) if add else [x for x in current if x != str(appid)]
    if dry_run:
        return f"would set E-Ink game_exclude_appids={json.dumps(wanted)}"
    r = _run([str(cli), "config", "set", f"game_exclude_appids={json.dumps(wanted)}"])
    return "E-Ink game_exclude_appids updated" if r.returncode == 0 else f"E-Ink config set failed: {r.stderr.strip()}"


# -- install / uninstall ------------------------------------------------------------------------

def apply(*, install: bool, dry_run: bool, steam_root: Path | None, home: Path | None = None) -> dict:
    home = home or Path(os.environ.get("HOME") or real_home())
    scratch = steam_root is not None
    root = steam_root or home / ".local/share/Steam"
    if not scratch and home.resolve() != real_home().resolve():
        raise ShortcutError(f"$HOME ({home}) is not the real home: refusing the real Steam root; "
                            "pass --steam-root <scratch copy>")
    layout = Layout(home)
    vdfs = find_vdfs(root)
    if not vdfs:
        raise ShortcutError(f"no Steam user config under {root}/userdata")
    plans = []
    for vdf in vdfs:
        new, info = plan(vdf.read_bytes() if vdf.exists() else None, layout, install=install)
        plans.append((vdf, new, info))
    result = {"app": APP_NAME, "appid": layout.appid, "appid_signed": _signed(layout.appid),
              "exe": layout.exe_quoted, "steam_root": str(root),
              "files": [{"vdf": str(v), **i} for v, _n, i in plans],
              "grid_art": art_names(layout.appid)}
    changed = any(i["changed"] for _v, _n, i in plans)
    art_missing = install and any(not (v.parent / "grid" / n).exists() for v, _n, _i in plans
                                  for n in art_names(layout.appid))
    if dry_run:
        result["would"] = ((["steam -shutdown", "write shortcuts.vdf"] if changed and not scratch else
                            ["write shortcuts.vdf"] if changed else []) +
                           (["render grid art"] if install and (changed or art_missing) else
                            ["remove grid art"] if not install else []) +
                           ([f"systemctl --user start {STEAM_UNIT}"] if changed and not scratch else []))
        result["eink_exclude"] = sync_eink_exclude(home, layout.appid, add=install, dry_run=True) \
            if not scratch else "skipped (scratch)"
        result["written"] = False
        return result
    restart = "none"
    if changed and not scratch:
        if gaming_mode_active():
            raise ShortcutError("Gaming Mode (gamescope) is active: stopping Steam there ends the session. "
                                "Switch to Desktop Mode and run this again.")
        games = running_games(layout.appid)
        if games:
            raise ShortcutError(f"a game is running ({', '.join(games)}); this restarts Steam")
        if steam_running():
            restart = "unit" if unit_active(STEAM_UNIT) else "process"
            stop_steam(unit=restart == "unit")
    try:
        stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        for (vdf, new, info), out in zip(plans, result["files"]):
            if info["changed"]:
                if vdf.exists():
                    out["backup"] = str(vdf.with_name(f"{vdf.name}.chaotic-launcher-bak-{stamp}"))
                    shutil.copy2(vdf, out["backup"])
                tmp = vdf.with_name(f".{vdf.name}.chaotic-launcher-tmp")
                tmp.write_bytes(new)
                parse(tmp.read_bytes())
                os.replace(tmp, vdf)
                out["written"] = True
            grid = vdf.parent / "grid"
            if install:
                out["art_written"] = write_art(grid, layout.appid)
            else:
                out["art_removed"] = remove_art(grid, layout.appid)
    finally:
        result["steam"] = start_steam(restart) if restart != "none" else "untouched"
    result["eink_exclude"] = sync_eink_exclude(home, layout.appid, add=install, dry_run=False) \
        if not scratch else "skipped (scratch)"
    result["written"] = True
    return result


def status(steam_root: Path | None = None, home: Path | None = None) -> dict:
    home = home or Path(os.environ.get("HOME") or real_home())
    layout = Layout(home)
    root = steam_root or home / ".local/share/Steam"
    users = []
    for vdf in find_vdfs(root):
        try:
            items = parse(vdf.read_bytes()) if vdf.exists() else parse(EMPTY)
            present = any(layout.is_ours(v) for _t, _k, v in _shortcuts(items))
        except (OSError, ShortcutError, IndexError, ValueError) as error:
            users.append({"vdf": str(vdf), "error": str(error)})
            continue
        grid = vdf.parent / "grid"
        users.append({"vdf": str(vdf), "installed": present,
                      "grid_art": [n for n in art_names(layout.appid) if (grid / n).exists()]})
    return {"app": APP_NAME, "appid": layout.appid, "exe": layout.exe_quoted, "users": users}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="chaotic-launcher steam-shortcut")
    ap.add_argument("action", choices=("install", "uninstall", "status"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--steam-root", help="scratch Steam root (never touches the running Steam)")
    args = ap.parse_args(argv)
    root = Path(args.steam_root) if args.steam_root else None
    try:
        out = status(root) if args.action == "status" else apply(
            install=args.action == "install", dry_run=args.dry_run, steam_root=root)
    except ShortcutError as error:
        print(json.dumps({"ok": False, "error": str(error)}, indent=1))
        return 1
    print(json.dumps(out, indent=1, default=str))
    return 0
