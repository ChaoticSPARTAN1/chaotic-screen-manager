# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Install / update / roll back / uninstall Chaotic Pixel inside $HOME (nothing outside /home).

Layout:
  ~/.local/share/chaotic-pixel/app/<version>-<hash>/   code copy; app/current -> it (atomic switch)
  ~/.local/bin/chaotic-pixel, chaotic-pixel-app, chaotic-pixel-bootstrap-python
  ~/.config/systemd/user/chaotic-pixel.service
  ~/.local/share/applications/chaotic-pixel.desktop, icons/hicolor/scalable/apps/chaotic-pixel.svg
  ~/.local/share/chaotic-pixel/import/stock-<version>/   read-only snapshot of stock settings/assets

The unit is only enabled/started with ``enable=True`` . The installer
never touches owner.json, the take-over marker, stock files, or shared global files.
"""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import shutil
from pathlib import Path

from .core.registry import OpError

REPO_ROOT = Path(__file__).resolve().parents[2]
COPY_ITEMS = ("src", "VERSION", "LICENSE", "NOTICE", "README.md", "install", "upstream", "docs")
KEEP_VERSIONS = 2
SNAPSHOT_ASSET_CAP = 200 << 20


def _same(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def real_systemd_refusal(paths) -> str | None:
    """Why this instance must not run real ``systemctl --user`` enable/start/disable/restart, or None.

    Only the default production layout (passwd home, default XDG dirs, no CHAOTIC_PIXEL_HOME) may
    drive the real user manager: a ``--prefix`` / scratch HOME install shares the real
    ``systemctl --user`` with the live session, so enabling there would start the real unit.
    """
    if paths.dev:
        return f"dev instance (CHAOTIC_PIXEL_HOME={paths.dev_root})"
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if not _same(paths.home, real_home):
        return f"non-default prefix: HOME={paths.home} is not the real home {real_home}"
    expected = {"systemd unit dir": (paths.systemd_user_dir, real_home / ".config/systemd/user"),
                "data dir": (paths.data_dir, real_home / ".local/share/chaotic-pixel"),
                "bin dir": (paths.bin_dir, real_home / ".local/bin")}
    for what, (have, want) in expected.items():
        if not _same(have, want):
            return f"non-default {what}: {have} (default {want})"
    return None


def _systemd_allowed(paths, allow_real_systemd: bool) -> tuple[bool, str | None]:
    reason = real_systemd_refusal(paths)
    return (reason is None or allow_real_systemd), reason


REFUSAL_HINT = ("real systemctl --user was NOT run; pass --allow-real-systemd (allow_real_systemd=true) only if "
                "you really mean to drive the live user manager from this layout")


def _template(name: str, source: Path = REPO_ROOT) -> str:
    return (source / "install" / "templates" / name).read_text()


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for item in COPY_ITEMS:
        base = root / item
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file()) if base.exists() else []
        for f in files:
            if "__pycache__" in f.parts:
                continue
            h.update(str(f.relative_to(root)).encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


def plan(paths, source: Path = REPO_ROOT) -> dict:
    version = (source / "VERSION").read_text().strip()
    vdir = paths.app_dir / f"{version}-{tree_hash(source)}"
    home = paths.home
    files = {
        "app_dir": vdir,
        "current": paths.app_dir / "current",
        "launcher": paths.bin_dir / "chaotic-pixel",
        "app_launcher": paths.bin_dir / "chaotic-pixel-app",
        "bootstrap": paths.bin_dir / "chaotic-pixel-bootstrap-python",
        "unit": paths.systemd_user_dir / "chaotic-pixel.service",
        "desktop": home / ".local/share/applications/chaotic-pixel.desktop",
        "icon": home / ".local/share/icons/hicolor/scalable/apps/chaotic-pixel.svg",
    }
    return {"version": version, "files": {k: str(v) for k, v in files.items()}, "_paths": files}


def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _switch_current(current: Path, target: Path) -> None:
    tmp = current.with_name(".current.tmp")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    os.symlink(target.name, tmp)
    os.replace(tmp, current)


def snapshot_stock(paths, dry_run: bool = False) -> dict:
    home = paths.home
    rel = paths.stock_release_json
    version = "unknown"
    try:
        r = json.loads(rel.read_text())
        version = f"{r.get('version', 'unknown')}-{r.get('build', '')}".strip("-")
    except (OSError, ValueError):
        pass
    dest = paths.import_dir / f"stock-{version}"
    sources = [home / ".config/JSAUX/jsaux-matrix-daemon/profiles.json",
               home / ".config/jsaux-pixel-refresh/preferences.json"]
    assets = home / ".local/share/jsaux-matrix/assets"
    out = {"dest": str(dest), "copied": [], "listed_not_copied": []}
    if dest.exists():
        out["note"] = "snapshot already present"
        return out
    total = 0
    asset_files = sorted(p for p in assets.rglob("*") if p.is_file()) if assets.is_dir() else []
    for f in sources:
        if f.exists():
            out["copied"].append(str(f))
            if not dry_run:
                dest.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dest / f.name)
    for f in asset_files:
        total += f.stat().st_size
        if total > SNAPSHOT_ASSET_CAP:
            out["listed_not_copied"].append(str(f))
            continue
        out["copied"].append(str(f))
        if not dry_run:
            target = dest / "assets" / f.relative_to(assets)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
    if not dry_run and dest.exists():
        for p in dest.rglob("*"):
            if p.is_file():
                os.chmod(p, 0o444)
    return out


def _runtime_step(paths, runner, dry_run: bool) -> dict:
    """the pinned private CPython is installed by default. No network -> system Python
    stays in use and doctor reports private_runtime as a warning."""
    from .core import doctor
    before = doctor.private_runtime_state(paths)
    lock = doctor.runtime_lock(paths)
    out = {"pinned": lock.get("VERSION"), "before": before["state"]}
    if before["state"] == "ok":
        out.update(installed=True, note="private runtime already at the pinned version")
        return out
    if os.environ.get("CHAOTIC_PIXEL_NO_NETWORK") and not os.environ.get("CHAOTIC_PIXEL_RUNTIME_TARBALL"):
        out.update(installed=False, note="network disabled (CHAOTIC_PIXEL_NO_NETWORK): system Python stays in use; "
                                         "later: chaotic-pixel runtime_bootstrap --confirm")
        return out
    if dry_run:
        out.update(would_run=f"{paths.bin_dir / 'chaotic-pixel-bootstrap-python'} (download {lock.get('URL')}, "
                             f"SHA-256 {lock.get('SHA256')})")
        return out
    r = doctor.run_bootstrap(paths, runner)
    after = doctor.private_runtime_state(paths)
    out.update(installed=after["state"] == "ok", after=after["state"], output=r["output"][-800:])
    if after["state"] != "ok":
        out["note"] = ("bootstrap failed (offline?): system Python stays in use; doctor reports private_runtime; "
                       "retry: chaotic-pixel runtime_bootstrap --confirm")
    else:
        for f in doctor.interpreter_cache_files(paths):
            try:
                f.unlink()   # the launcher re-probes and now picks the private runtime first
            except OSError:
                pass
    return out


def install(paths, runner, source: Path = REPO_ROOT, dry_run: bool = False, enable: bool = False,
            runtime: bool = True, allow_real_systemd: bool = False) -> dict:
    p = plan(paths, source)
    f = p["_paths"]
    actions = []
    if not (source / "src/main.py").exists():
        raise OpError("bad_source", f"{source} is not a chaotic-pixel checkout")
    actions.append(f"copy {', '.join(COPY_ITEMS)} -> {f['app_dir']}")
    actions.append(f"point {f['current']} -> {f['app_dir'].name}")
    for k in ("launcher", "app_launcher", "bootstrap", "unit", "desktop", "icon"):
        actions.append(f"write {f[k]}")
    actions.append(f"snapshot stock settings -> {paths.import_dir}/stock-<version>/")
    if runtime:
        actions.append(f"install the pinned private CPython into {paths.data_dir / 'runtime/python'} "
                       "(bootstrap-python, SHA-256 checked; skipped when already at the pinned version)")
    else:
        actions.append("(private runtime NOT installed: --no-runtime)")
    systemd_ok, refusal = _systemd_allowed(paths, allow_real_systemd)
    unit = "chaotic-pixel.service"
    service_steps = [("daemon-reload",), ("enable", unit), ("restart", unit)]
    if enable and systemd_ok:
        actions.extend("systemctl --user " + " ".join(step) for step in service_steps)
    elif enable:
        actions.append(f"(unit NOT enabled: {refusal}; {REFUSAL_HINT})")
    else:
        actions.append("(unit NOT enabled: pass enable=true to start it)")
    if dry_run:
        return {"dry_run": True, "version": p["version"], "actions": actions, "files": p["files"],
                "stock_snapshot": snapshot_stock(paths, dry_run=True),
                "runtime": _runtime_step(paths, runner, True) if runtime else {"skipped": "--no-runtime"}}
    vdir: Path = f["app_dir"]
    if not vdir.exists():
        tmp = vdir.with_name(vdir.name + ".partial")
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        for item in COPY_ITEMS:
            s = source / item
            if s.is_dir():
                shutil.copytree(s, tmp / item, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            elif s.exists():
                shutil.copy2(s, tmp / item)
        os.replace(tmp, vdir)
    _switch_current(f["current"], vdir)
    subst = {"@HOME@": str(paths.home), "@APP_CURRENT@": str(f["current"]), "@LAUNCHER@": str(f["launcher"]),
             "@DATA_DIR@": str(paths.data_dir), "@STATE_DIR@": str(paths.state_dir)}

    def render(name):
        text = _template(name, source)
        for k, v in subst.items():
            text = text.replace(k, v)
        return text

    _write(f["launcher"], render("chaotic-pixel.sh"), 0o755)
    _write(f["app_launcher"], render("chaotic-pixel-app.sh"), 0o755)
    _write(f["bootstrap"], (source / "install/bootstrap-python.sh").read_text(), 0o755)
    _write(f["unit"], render("chaotic-pixel.service"))
    _write(f["desktop"], render("chaotic-pixel.desktop"))
    from .integrations.steam_shortcut import ICON_SVG
    _write(f["icon"], ICON_SVG)
    lock = source / "install/python-runtime.lock"
    if lock.exists():
        _write(paths.data_dir / "runtime/python-runtime.lock", lock.read_text())
    snap = snapshot_stock(paths)
    pruned = _prune(paths, keep=vdir)
    rt = _runtime_step(paths, runner, False) if runtime else {"skipped": "--no-runtime"}
    out = {"installed": str(vdir), "version": p["version"], "files": p["files"], "stock_snapshot": snap,
           "pruned": pruned, "runtime": rt, "enabled": False}
    if enable and systemd_ok:
        for step in service_steps:
            result = runner.run(["systemctl", "--user", *step], timeout=30)
            output = (result.text + result.err).strip()
            if not result.ok:
                raise OpError("service_update_failed", f"systemctl --user {' '.join(step)} failed",
                              hint="Check the user service and rerun the installer.", output=output)
            if step[0] == "enable":
                out["enable_output"] = output
        out["enabled"] = True
    elif enable:
        out["enable_refused"] = f"{refusal}; {REFUSAL_HINT}"
    return out


def versions(paths) -> list[Path]:
    if not paths.app_dir.exists():
        return []
    return sorted((d for d in paths.app_dir.iterdir() if d.is_dir() and not d.is_symlink()
                   and not d.name.endswith(".partial")), key=lambda d: d.stat().st_mtime)


def _prune(paths, keep: Path) -> list[str]:
    vs = [v for v in versions(paths) if v != keep]
    removed = []
    for old in vs[: max(0, len(vs) - (KEEP_VERSIONS - 1))]:
        shutil.rmtree(old, ignore_errors=True)
        removed.append(old.name)
    return removed


def rollback(paths, runner, dry_run: bool = False, allow_real_systemd: bool = False) -> dict:
    cur = paths.app_dir / "current"
    target = os.path.realpath(cur) if cur.exists() else None
    prev = [v for v in versions(paths) if str(v) != target]
    if not prev:
        raise OpError("no_previous_version", "only one installed version")
    to = prev[-1]
    if dry_run:
        return {"dry_run": True, "from": target, "to": str(to)}
    _switch_current(cur, to)
    ok, refusal = _systemd_allowed(paths, allow_real_systemd)
    out = {"from": target, "to": str(to)}
    if ok:
        runner.run(["systemctl", "--user", "try-restart", "chaotic-pixel.service"], timeout=30)
    else:
        out["restart_refused"] = f"{refusal}; {REFUSAL_HINT}"
    return out


def uninstall(paths, runner, purge: bool = False, dry_run: bool = False, owner: str = "stock",
              registrations_present: bool = False, allow_real_systemd: bool = False) -> dict:
    if owner == "chaotic":
        raise OpError("owner_is_chaotic", "Chaotic Pixel owns the panel; run `chaotic-pixel handback --confirm` "
                                          "first so stock drives it again")
    if registrations_present:
        raise OpError("shared_entries_present", "MCP registrations or hooks of ours are still installed",
                      hint="run first: chaotic-pixel unregister --confirm; chaotic-pixel hooks uninstall --confirm; "
                           "chaotic-pixel steam-shortcut uninstall --confirm")
    p = plan(paths)["_paths"]
    targets = [p["launcher"], p["app_launcher"], p["bootstrap"], p["unit"], p["desktop"], p["icon"], paths.app_dir,
               paths.data_dir / "runtime",
               paths.home / ".config/systemd/user.control/gamescope-mangoapp.service.d/90-jsaux-pixel.conf"]
    if purge:
        targets += [paths.config_dir, paths.state_dir, paths.data_dir, paths.cache_dir]
    cmds = ["systemctl --user disable --now chaotic-pixel.service", "systemctl --user daemon-reload"]
    if dry_run:
        return {"dry_run": True, "remove": [str(t) for t in targets if t.exists() or t.is_symlink()], "run": cmds}
    systemd_ok, refusal = _systemd_allowed(paths, allow_real_systemd)
    if systemd_ok:
        runner.run(["systemctl", "--user", "disable", "--now", "chaotic-pixel.service"], timeout=30)
    removed = []
    for t in targets:
        if t.is_symlink() or t.is_file():
            t.unlink()
            removed.append(str(t))
        elif t.is_dir():
            shutil.rmtree(t)
            removed.append(str(t))
    out = {"removed": removed, "note": "jsaux-* files untouched; ~/.local/bin/codex untouched"}
    if systemd_ok:
        runner.run(["systemctl", "--user", "daemon-reload"], timeout=20)
    else:
        out["systemd_refused"] = f"{refusal}; {REFUSAL_HINT}"
    return out


