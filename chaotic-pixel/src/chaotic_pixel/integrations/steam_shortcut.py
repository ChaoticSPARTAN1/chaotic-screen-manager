# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The "Chaotic Pixel" non-Steam shortcut for Gaming Mode (Steam's Deck UI has no Add-Game dialog).

Procedure (the real run needs the user's go-ahead and happens never while a game runs or inside a
gamescope Gaming Mode session, where stopping Steam ends the session):
 1. back up shortcuts.vdf; 2. parse it and require a byte-identical re-serialisation;
 3. ``steam -shutdown`` and wait until no steam process remains (Steam rewrites the file on exit) --
    only for a production instance editing the real user's Steam root; scratch roots and dev
    instances never touch the running Steam;
 4. append the entry and write atomically; 5. grid art from our SVG with rsvg-convert;
 6. ``systemctl --user start app-steam@autostart.service``; 7. verify the entry.
"""

from __future__ import annotations

import binascii
import os
import pwd
import time
from pathlib import Path

from ..core.registry import OpError
from ..data import procscan, vdf
from . import ledger
from .sharedfile import edit_shared_file

APP_NAME = "Chaotic Pixel"
STEAM_UNIT = "app-steam@autostart.service"
GAMESCOPE_UNITS = ("gamescope-session.service", "gamescope-session.target")   # same rule as chaotic-launcher


def gaming_mode_active(runner) -> bool:
    """A gamescope Gaming Mode session is running (stopping Steam there ends the session)."""
    if os.environ.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope":
        return True
    for unit in GAMESCOPE_UNITS:
        try:
            r = runner.run(["systemctl", "--user", "is-active", unit], timeout=10)
        except Exception:
            continue
        if r.text.strip() == "active":
            return True
    return False

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="12" fill="#101018"/>
<g fill="#60a5fa"><rect x="10" y="12" width="8" height="8"/><rect x="22" y="12" width="8" height="8"/>
<rect x="34" y="24" width="8" height="8"/><rect x="46" y="12" width="8" height="8"/></g>
<g fill="#34d399"><rect x="10" y="36" width="8" height="8"/><rect x="22" y="48" width="8" height="8"/></g>
<g fill="#c084fc"><rect x="34" y="48" width="8" height="8"/><rect x="46" y="36" width="8" height="8"/></g>
</svg>
"""


def banner_svg(w: int, h: int) -> str:
    s = min(w, h) // 3
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="#101018"/>'
            f'<g transform="translate({(w - s) // 2},{h // 6}) scale({s / 64})">{ICON_SVG.split(">", 1)[1].rsplit("</svg>", 1)[0]}</g>'
            f'<text x="{w // 2}" y="{h - h // 8}" font-family="sans" font-weight="bold" font-size="{max(12, h // 10)}" '
            f'fill="#e5e7eb" text-anchor="middle">Chaotic Pixel</text></svg>')


def shortcut_appid(exe: str, name: str) -> int:
    """Steam's id for a non-Steam shortcut: crc32(exe + name) | 0x80000000 (unsigned)."""
    return (binascii.crc32((exe + name).encode()) & 0xFFFFFFFF) | 0x80000000


def to_int32(u: int) -> int:
    return u - (1 << 32) if u >= 1 << 31 else u


def shortcut_files(steam_root: Path) -> list[Path]:
    return sorted((steam_root / "userdata").glob("*/config/shortcuts.vdf"))


def user_config_dirs(steam_root: Path) -> list[Path]:
    return sorted(p for p in (steam_root / "userdata").glob("*/config") if p.is_dir())


def _entries(root: vdf.BinNode) -> vdf.BinNode:
    sc = root.get("shortcuts")
    if not isinstance(sc, vdf.BinNode):
        raise OpError("vdf_unexpected", "shortcuts.vdf has no 'shortcuts' map")
    return sc


def find_ours(root: vdf.BinNode, exe: str) -> str | None:
    for _t, key, entry in _entries(root):
        if isinstance(entry, vdf.BinNode) and entry.get("AppName") == APP_NAME and \
                entry.get("Exe", "").strip('"') == exe:
            return key
    return None


def make_entry(exe: str, start_dir: str, icon: str) -> vdf.BinNode:
    appid = to_int32(shortcut_appid(f'"{exe}"', APP_NAME))
    e = vdf.BinNode()
    for t, k, v in [(vdf.T_INT32, "appid", appid), (vdf.T_STR, "AppName", APP_NAME), (vdf.T_STR, "Exe", f'"{exe}"'),
                    (vdf.T_STR, "StartDir", f'"{start_dir}"'), (vdf.T_STR, "icon", icon), (vdf.T_STR, "ShortcutPath", ""),
                    (vdf.T_STR, "LaunchOptions", ""), (vdf.T_INT32, "IsHidden", 0), (vdf.T_INT32, "AllowDesktopConfig", 1),
                    (vdf.T_INT32, "AllowOverlay", 1), (vdf.T_INT32, "OpenVR", 0), (vdf.T_INT32, "Devkit", 0),
                    (vdf.T_STR, "DevkitGameID", ""), (vdf.T_INT32, "DevkitOverrideAppID", 0),
                    (vdf.T_INT32, "LastPlayTime", 0), (vdf.T_STR, "FlatpakAppID", ""), (vdf.T_MAP, "tags", vdf.BinNode())]:
        e.append((t, k, v))
    return e


def _load_checked(raw: bytes | None) -> vdf.BinNode:
    if raw is None:
        root = vdf.BinNode()
        root.append((vdf.T_MAP, "shortcuts", vdf.BinNode()))
        return root
    root = vdf.loads_binary(raw)
    if vdf.dumps_binary(root) != raw:
        raise OpError("vdf_roundtrip_failed", "shortcuts.vdf does not re-serialise byte-identically; nothing changed")
    return root


def plan_install(raw: bytes | None, exe: str, start_dir: str, icon: str) -> bytes | None:
    root = _load_checked(raw)
    if find_ours(root, exe) is not None:
        return raw
    sc = _entries(root)
    idx = 0
    while sc.get(str(idx)) is not None:
        idx += 1
    sc.append((vdf.T_MAP, str(idx), make_entry(exe, start_dir, icon)))
    return vdf.dumps_binary(root)


def empty_file() -> bytes:
    """What a shortcuts.vdf with no entries looks like (as we create it)."""
    return vdf.dumps_binary(_load_checked(None))


def plan_uninstall(raw: bytes | None, exe: str) -> bytes | None:
    if raw is None:
        return None
    root = _load_checked(raw)
    key = find_ours(root, exe)
    if key is None:
        return raw
    sc = _entries(root)
    sc.remove(key)
    # Steam numbers entries 0..n-1; renumber the ones after ours to keep that invariant
    renum = vdf.BinNode()
    for i, (t, _k, v) in enumerate(sc):
        renum.append((t, str(i), v))
    sc[:] = renum
    return vdf.dumps_binary(root)


def real_steam_root() -> Path:
    """The Steam root of the *real* user (from passwd, not ``$HOME``, so a scratch HOME never matches)."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/share/Steam"


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


class SteamShortcut:
    """Install/remove the shortcut in ``steam_root``.

    Steam is stopped and restarted **only** when this is a production instance editing the
    real user's Steam root (``manage_steam``). A dev instance (``CHAOTIC_PIXEL_HOME``) or a scratch
    ``--steam-root`` never sends anything to the real Steam: the file is edited directly. A dev
    instance refuses to edit the real Steam root at all.
    """

    def __init__(self, paths, runner, steam_root: str | None = None, steam_running=None, game_running=None,
                 sleep=time.sleep, manage_steam: bool | None = None, gaming_mode=None) -> None:
        self.paths = paths
        self.runner = runner
        self.root = paths.steam_root(steam_root)
        self.exe = str(paths.bin_dir / "chaotic-pixel-app")
        self.start_dir = str(paths.home)
        is_real = _same_dir(self.root, real_steam_root())
        self.is_real_root = is_real
        self.manage_steam = (is_real and not paths.dev) if manage_steam is None else manage_steam
        self.steam_running = steam_running or (lambda: bool(procscan.process_running(["steam"])))
        self.game_running = game_running or (lambda: procscan.pick_game(procscan.find_games()) is not None)
        self.gaming_mode = gaming_mode or (lambda: gaming_mode_active(self.runner))
        self.sleep = sleep

    def status(self) -> dict:
        out = []
        for f in shortcut_files(self.root):
            try:
                root = vdf.loads_binary(f.read_bytes())
                key = find_ours(root, self.exe)
                entry = _entries(root).get(key) if key is not None else None
                appid = (entry.get("appid") & 0xFFFFFFFF) if entry is not None else None
                grid = f.parent / "grid"
                art = sorted(p.name for p in grid.glob(f"{appid}*")) if appid else []
                out.append({"file": str(f), "installed": key is not None, "appid": appid, "grid_art": art})
            except (OSError, ValueError, OpError) as exc:
                out.append({"file": str(f), "error": str(exc)})
        return {"steam_root": str(self.root), "users": out, "exe": self.exe, "manages_real_steam": self.manage_steam}

    def _targets(self) -> list[Path]:
        if self.paths.dev and self.is_real_root:
            raise OpError("dev_instance_real_steam", "a dev instance (CHAOTIC_PIXEL_HOME) never edits the real "
                          f"Steam root {self.root}", hint="pass --steam-root <scratch copy>")
        cfgs = user_config_dirs(self.root)
        if not cfgs:
            raise OpError("no_steam_user", f"no userdata/*/config under {self.root}")
        return [c / "shortcuts.vdf" for c in cfgs]

    def _refuse_unsafe_restart(self, verb: str) -> None:
        if not self.manage_steam:
            return
        if self.gaming_mode():
            raise OpError("gaming_mode_active", f"Gaming Mode (gamescope) is active: {verb} the shortcut stops "
                          "Steam, which ends the session", hint="switch to Desktop Mode and run it again")
        if self.game_running():
            raise OpError("game_running", f"a game is running; {verb} the shortcut restarts Steam")

    def _steam_plan(self) -> list[str]:
        if not self.manage_steam:
            return ["(scratch root or dev instance: the real Steam is not touched)", "write shortcuts.vdf",
                    "grid art"]
        return ["steam -shutdown", "(wait for steam to exit)", "write shortcuts.vdf", "grid art",
                f"systemctl --user start {STEAM_UNIT}"]

    def _stop_steam(self, log: list) -> None:
        """Send ``steam -shutdown`` and wait. The caller restarts Steam in ``finally`` whatever happens."""
        log.append("steam -shutdown")
        self.runner.run(["steam", "-shutdown"], timeout=30)
        for _ in range(120):
            if not self.steam_running():
                return
            self.sleep(0.5)
        raise OpError("steam_shutdown_sent", "steam -shutdown was sent but Steam did not exit within 60 s; "
                      "shortcuts.vdf was NOT changed; a Steam start was requested",
                      hint="wait until Steam is idle (no download/update) and retry")

    def _start_steam(self, log: list) -> None:
        log.append(f"systemctl --user start {STEAM_UNIT}")
        try:
            self.runner.run(["systemctl", "--user", "start", STEAM_UNIT], timeout=30)
        except Exception as exc:  # never mask the original outcome; report it
            log.append(f"steam start failed: {exc}")

    def _with_steam_stopped(self, work, log: list):
        """Run ``work()`` with the real Steam stopped (when we manage it), always restarting it once
        a shutdown was sent."""
        if not self.manage_steam:
            log.append("real Steam not touched (scratch root or dev instance)")
            return work()
        if not self.steam_running():
            log.append("Steam not running: file edited directly, Steam not started")
            return work()
        try:
            self._stop_steam(log)
            return work()
        finally:   # once steam -shutdown went out, always ask Steam to come back
            self._start_steam(log)

    def _grid_art(self, cfg: Path, appid: int, dry_run: bool, log: list) -> list[str]:
        """Render the five grid images. Only the ones that did not exist before are recorded in the
        ledger (with their SHA-256), so uninstall removes exactly what we created."""
        tool = self.runner.which("rsvg-convert")
        made = []
        created: dict[str, str] = {}
        sizes = {f"{appid}p.png": (600, 900), f"{appid}.png": (920, 430), f"{appid}_hero.png": (1920, 620),
                 f"{appid}_logo.png": (640, 360), f"{appid}_icon.png": (256, 256)}
        if not tool:
            log.append("rsvg-convert missing: grid art skipped")
            return made
        grid = cfg / "grid"
        new_dirs = [] if grid.exists() else ledger.missing_dirs(grid / "x")
        for name, (w, h) in sizes.items():
            log.append(f"rsvg-convert -> {grid / name}")
            if dry_run:
                continue
            grid.mkdir(parents=True, exist_ok=True)
            existed = (grid / name).exists()
            svg = ICON_SVG if name.endswith("_icon.png") else banner_svg(w, h)
            r = self.runner.run([tool, "-w", str(w), "-h", str(h), "-o", str(grid / name)], input=svg.encode(),
                                timeout=30)
            if r.ok:
                made.append(name)
                sha = ledger.sha256(grid / name)
                if not existed and sha:
                    created[str(grid / name)] = sha
        if not dry_run and (created or new_dirs):
            ledger.record(self.paths, cfg / "shortcuts.vdf", dirs=new_dirs, extra=created)
        return made

    def _remove_created_art(self, target: Path, dry_run: bool) -> dict:
        """Delete the grid art (and grid dir) the ledger says install created, if still unchanged."""
        e = ledger.entry(self.paths, target)
        removed, kept = [], []
        for f, sha in sorted((e.get("extra") or {}).items()):
            cur = ledger.sha256(Path(f))
            if cur is None:
                continue
            if cur != sha:
                kept.append(f)     # someone replaced it: not ours any more
                continue
            removed.append(f)
            if not dry_run:
                Path(f).unlink()
        if not dry_run:
            grid_dirs = [d for d in e.get("dirs", []) if Path(d).name == "grid"]
            ledger.remove_dirs(grid_dirs)
            e.pop("extra", None)
            e["dirs"] = [d for d in e.get("dirs", []) if d not in grid_dirs]
            if not target.exists():
                e = {}
            ledger.update(self.paths, target, e)
        return {"removed": removed, "kept_changed": kept}

    def _edit(self, target: Path, transform, dry_run: bool):
        return edit_shared_file(target, transform, dry_run=dry_run, render=vdf.render_binary_bytes)

    def install(self, dry_run: bool = False) -> dict:
        targets = self._targets()
        transform = lambda raw: plan_install(raw, self.exe, self.start_dir, "")  # noqa: E731
        plans = {t: self._edit(t, transform, True) for t in targets}
        if not any(p.changed for p in plans.values()):
            return {"changed": False, "status": self.status(), "notes": ["already installed"]}
        if dry_run:
            return {"changed": True, "dry_run": True, "files": [p.as_dict() for p in plans.values()],
                    "would_run": self._steam_plan()}
        self._refuse_unsafe_restart("installing")
        log: list[str] = []

        def work():
            results = []
            for t in targets:
                existed = t.exists()
                res = self._edit(t, transform, False)
                if res.changed and not existed:
                    ledger.record(self.paths, t, created_file=True)
                results.append(res.as_dict())
                root = vdf.loads_binary(t.read_bytes())
                key = find_ours(root, self.exe)
                appid = _entries(root).get(key).get("appid") & 0xFFFFFFFF
                results[-1]["grid_art"] = self._grid_art(t.parent, appid, False, log)
            return results

        results = self._with_steam_stopped(work, log)
        return {"changed": True, "files": results, "log": log, "status": self.status()}

    def _uninstall_transform(self, target: Path):
        created = ledger.entry(self.paths, target).get("file")

        def transform(raw):
            new = plan_uninstall(raw, self.exe)
            if created and new is not None and new == empty_file():
                return None   # we created the file and nothing else is in it: remove it again
            return new
        return transform

    def uninstall(self, dry_run: bool = False) -> dict:
        targets = [t for t in self._targets() if t.exists()]
        plans = {t: self._edit(t, self._uninstall_transform(t), True) for t in targets}
        art = {t: self._remove_created_art(t, True) for t in targets}
        if not any(p.changed for p in plans.values()) and not any(a["removed"] for a in art.values()):
            return {"changed": False, "notes": ["not installed"]}
        if dry_run:
            return {"changed": True, "dry_run": True, "files": [dict(p.as_dict(), grid_art=art[t])
                                                                for t, p in plans.items()],
                    "would_run": self._steam_plan()}
        self._refuse_unsafe_restart("removing")
        log: list[str] = []

        def work():
            results = []
            for t in targets:
                res = edit_shared_file(t, self._uninstall_transform(t), render=vdf.render_binary_bytes,
                                       backup_on_delete=False).as_dict()
                res["grid_art"] = self._remove_created_art(t, False)
                results.append(res)
            return results

        results = self._with_steam_stopped(work, log)
        return {"changed": True, "files": results, "log": log}
