# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Ownership of the panel between the stock JSAUX daemon and Chaotic,
plus the read-only Decky-removal preflight (section 10).

Exactly one daemon may talk to the panel.  ``OWNER_CHAOTIC`` exists <=> Chaotic owns it;
our unit has ``ConditionPathExists=`` on it and the stock unit gets an additive
drop-in with the negated condition, so attempts by Decky or the stock desktop app to
start the stock daemon become clean no-ops.  Every path through ``handoff`` ends with
exactly one daemon allowed to run and being retried by systemd -- never none.

LIVE-phase commands.  Tests drive them with a fake ``systemctl`` on ``PATH`` and a
scratch ``CHAOTIC_EINK_HOME``.
"""
from __future__ import annotations

import contextlib
import fcntl
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from . import health, paths, sysd, templating
from .fsutil import atomic_write_json, atomic_write_text, read_json

STOCK_HEALTH = f"http://{paths.HOST}:{paths.STOCK_PORT}/v1/health"
SETTINGS_IMPORT = ("settings.json", "performance-history.json", "custom-assets", "game-artwork")
ProgressFn = Callable[[str], None]


class HandoffError(RuntimeError):
    pass


def _noop(_message: str) -> None:
    pass


def systemctl(*args: str, check: bool = False, timeout: float = 60) -> subprocess.CompletedProcess:
    """``systemctl --user``; state changes are refused in scratch/dry-run mode (sysd.py)."""
    return sysd.systemctl(*args, check=check, timeout=timeout)


def _guard_real_systemd() -> None:
    """Refuse a handoff up front (before any flag or lease) when it would hit real units."""
    try:
        sysd.check_allowed(("stop", paths.STOCK_SERVICE_UNIT))
    except sysd.RealSystemdRefused as error:
        raise HandoffError(str(error)) from error


def unit_show(unit: str, *props: str) -> dict:
    proc = systemctl("show", unit, *(f"-p{p}" for p in props))
    out = {}
    for line in proc.stdout.splitlines():
        key, _, value = line.partition("=")
        out[key] = value
    return out


def _http_ok(url: str, timeout: float = 2.0) -> Optional[dict]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 loopback
            return json.loads(response.read())
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, TimeoutError):
        # HTTPException: a garbled or empty reply (BadStatusLine, RemoteDisconnected is an OSError),
        # e.g. a TCP self-connect to a free loopback port that echoes the request back
        return None


def stock_port_url() -> str:
    return os.environ.get("CHAOTIC_EINK_STOCK_HEALTH_URL", STOCK_HEALTH)


def chaotic_health_url() -> str:
    return f"http://{paths.HOST}:{os.environ.get('CHAOTIC_EINK_PORT') or paths.PORT}/v1/chaotic/health"


def stock_answering() -> bool:
    return _http_ok(stock_port_url()) is not None


def ble_lock_path() -> Path:
    return Path(os.environ.get("JSAUX_SHARED_BLE_ADAPTER_LOCK", "") or paths.SHARED_BLE_ADAPTER_LOCK)


def priority_path() -> Path:
    return Path(os.environ.get("JSAUX_SHARED_BLE_FOREGROUND_PRIORITY", "") or paths.SHARED_BLE_FOREGROUND_PRIORITY)


# -- stock viability ------------------------------------------------------------------

def _exec_start_script(value: str) -> Optional[str]:
    match = re.search(r"argv\[\]=([^;]*);", value) or re.search(r"(\S+eink_daemon\.py)", value)
    if not match:
        return None
    for token in match.group(1).split():
        if token.endswith(".py"):
            return token
    return None


def stock_viable(*, abi: str | None = None, probe_timeout: float = 10.0) -> tuple[bool, str]:
    info = unit_show(paths.STOCK_SERVICE_UNIT, "LoadState", "ExecStart", "WorkingDirectory")
    if info.get("LoadState") != "loaded":
        return False, f"stock unit not loaded ({info.get('LoadState') or 'unknown'})"
    script = _exec_start_script(info.get("ExecStart", ""))
    workdir = info.get("WorkingDirectory", "")
    if not script or not Path(script).is_file() or (workdir and not Path(workdir).is_dir()):
        return False, "missing files"
    py_modules = Path(script).parent / "py_modules"
    if not py_modules.is_dir():
        return False, "missing files"
    abi = abi or os.environ.get("CHAOTIC_EINK_FAKE_ABI") or "cp%d%d" % sys.version_info[:2]
    if not list((py_modules / "PIL").glob(f"_imaging.cpython-{abi[2:]}-*.so")):
        return False, f"no natives for {abi}"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "PYTHONPATH": str(py_modules),
           "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run([os.environ.get("CHAOTIC_EINK_STOCK_PYTHON", "/usr/bin/python3"), "-B", "-c",
                               "import PIL._imaging, dbus_fast, aiohttp, bleak"],
                              capture_output=True, text=True, timeout=probe_timeout, env=env, cwd="/")
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, f"import probe failed: {error}"
    if proc.returncode != 0:
        first = (proc.stderr.strip().splitlines() or ["?"])[-1]
        return False, f"import probe failed: {first}"
    return True, "ok"


# -- primitives -------------------------------------------------------------------------

@contextlib.contextmanager
def ble_lease(timeout: float = 120.0):
    path = ble_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise HandoffError("timed out waiting for the shared BLE adapter lease (a transfer is running)")
                time.sleep(0.2)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def wait_foreground_token(progress: ProgressFn, max_wait: float = 180.0, sleep=time.sleep) -> str:
    """Wait out a non-expired foreign foreground-priority token (we never rewrite it)."""
    data = read_json(priority_path(), None)
    if not isinstance(data, dict):
        return "none"
    expires = float(data.get("expires_at") or 0)
    remaining = expires - time.time()
    if remaining <= 0:
        return "expired"
    source = str(data.get("source") or "")
    pid = data.get("pid")
    if pid is not None and not _pid_alive(pid):
        return "owner gone"
    if "desktop" in source:
        progress("A JSAUX E-INK window holds Bluetooth priority: close it (waiting for the token to expire)")
    waited = 0.0
    while remaining > 0 and waited < max_wait:
        progress(f"waiting {int(remaining)}s for the foreground Bluetooth token from {source or 'another app'}")
        step = min(5.0, remaining)
        sleep(step)
        waited += step
        remaining = expires - time.time()
    return "waited"


def port_stays_closed(seconds: int = 5, sleep=time.sleep) -> bool:
    for _ in range(seconds):
        if stock_answering():
            return False
        sleep(1)
    return not stock_answering()


def poll(fn: Callable[[], bool], timeout: float, interval: float = 1.0, sleep=time.sleep) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if fn():
            return True
        if time.monotonic() >= deadline:
            return False
        sleep(interval)


def install_dropin() -> bool:
    path = templating.dropin_path()
    text = templating.dropin_text()
    if path.exists() and path.read_text() == text:
        return False
    atomic_write_text(path, text)
    return True


def create_flag() -> None:
    paths.owner_flag().parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(paths.owner_flag(), f"chaotic owns the panel since {time.ctime()}\n")


def remove_flag() -> None:
    with contextlib.suppress(FileNotFoundError):
        paths.owner_flag().unlink()


def stock_unit_exists() -> bool:
    return unit_show(paths.STOCK_SERVICE_UNIT, "LoadState").get("LoadState") == "loaded"


def import_stock_settings(*, force: bool = False, progress: ProgressFn = _noop) -> list[str]:
    source = paths.stock_settings_dir()
    target = paths.config_dir()
    marker = target / ".stock-settings-imported"
    if marker.exists() and not force:
        return []
    if not source.is_dir():
        progress("no stock settings found; starting from upstream defaults")
        return []
    copied = []
    for name in SETTINGS_IMPORT:
        src = source / name
        dst = target / name
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
            copied.append(name)
        elif src.is_file():
            if name == "settings.json":
                data = read_json(src, {}) or {}
                data.pop("agent_token", None)
                old, new = str(source), str(target)
                text = json.dumps(data)
                text = text.replace(json.dumps(old)[1:-1], json.dumps(new)[1:-1])
                atomic_write_json(dst, json.loads(text))
            else:
                shutil.copy2(src, dst)
            copied.append(name)
    atomic_write_text(marker, time.ctime() + "\n")
    progress(f"imported stock settings: {', '.join(copied) or 'nothing'}")
    return copied


# -- handoff ------------------------------------------------------------------------------

def status() -> dict:
    owner = "chaotic" if paths.owner_flag().exists() else "stock"
    ours = unit_show(paths.SERVICE_UNIT, "ActiveState", "UnitFileState", "MainPID")
    stock = unit_show(paths.STOCK_SERVICE_UNIT, "ActiveState", "LoadState", "MainPID")
    chaotic_health = _http_ok(chaotic_health_url())
    stock_health = _http_ok(stock_port_url())
    conflicts = []
    if owner == "chaotic" and stock_health:
        conflicts.append("stock daemon answers on 39062 while Chaotic owns the panel")
    if owner == "stock" and chaotic_health and not chaotic_health.get("dry_run") and not chaotic_health.get("standby"):
        conflicts.append("Chaotic daemon is active and not in standby while stock owns the panel")
    summary = "owner: chaotic" if owner == "chaotic" else "owner: stock, Chaotic parked"
    return {"owner": owner, "summary": summary, "chaotic_unit": ours, "stock_unit": stock,
            "chaotic_health": bool(chaotic_health), "stock_health": bool(stock_health),
            "dropin_installed": templating.dropin_path().exists(), "conflicts": conflicts}


def already_chaotic() -> bool:
    """Owner flag set, our unit active, our daemon ready and not parked, stock silent."""
    if not paths.owner_flag().exists():
        return False
    if unit_show(paths.SERVICE_UNIT, "ActiveState").get("ActiveState") != "active":
        return False
    h = _http_ok(chaotic_health_url()) or {}
    return bool(h.get("ready")) and not h.get("standby") and not h.get("dry_run") and not _http_ok(stock_port_url())


def handoff_chaotic(*, reimport_settings: bool = False, progress: ProgressFn = _noop,
                    sleep=time.sleep, connect_timeout: float = 90.0) -> dict:
    from . import runtime
    _guard_real_systemd()
    progress("checking the Chaotic runtime")
    try:
        runtime.ensure_runtime("daemon")
    except runtime.RuntimeUnavailable as error:
        raise HandoffError(f"Chaotic runtime is not usable: {error.reason}") from error
    if not (paths.systemd_user_dir() / paths.SERVICE_UNIT).exists():
        raise HandoffError("Chaotic unit is not installed; run install.sh first")
    if not reimport_settings and already_chaotic():
        # Re-running setup on a machine Chaotic already runs: nothing to hand over.  Taking the
        # Bluetooth lease here would wait on our own daemon's transfers (found by the installer test).
        progress("Chaotic already owns the panel and its daemon is running: nothing to do")
        return {"ok": True, "owner": "chaotic", "message": "Chaotic already owns the panel", "changed": False}
    if install_dropin():
        progress("installed the stock-unit drop-in")
    systemctl("daemon-reload")
    progress("taking the shared Bluetooth lease (no stock frame in flight)")
    with ble_lease():
        wait_foreground_token(progress, sleep=sleep)
        create_flag()
        progress("ownership flag created; stopping the stock daemon")
        if stock_unit_exists():
            systemctl("stop", paths.STOCK_SERVICE_UNIT)
        if not port_stays_closed(5, sleep=sleep):
            remove_flag()
            raise HandoffError("stock daemon still answers on 39062 after stop; aborted, nothing changed")
        if reimport_settings or not (paths.config_dir() / ".stock-settings-imported").exists():
            import_stock_settings(force=reimport_settings, progress=progress)
    progress("enabling and starting the Chaotic daemon")
    systemctl("reset-failed", paths.SERVICE_UNIT)
    started = systemctl("enable", "--now", paths.SERVICE_UNIT)
    failure = None
    if started.returncode != 0:
        failure = f"systemctl enable --now failed: {started.stderr.strip()}"
    else:
        healthy = poll(lambda: bool((_http_ok(chaotic_health_url()) or {}).get("ready")), 30, sleep=sleep)
        if not healthy:
            failure = "Chaotic daemon did not become ready within 30 s"
        else:
            connected = poll(lambda: bool((_http_ok(chaotic_health_url()) or {}).get("connected")),
                             connect_timeout, sleep=sleep)
            if not connected:
                failure = f"panel did not connect within {int(connect_timeout)} s"
    if failure is None:
        health.clear_attention("handoff_failed_both")
        return {"ok": True, "owner": "chaotic", "message": "Chaotic owns the panel"}
    return _rollback_to_stock(failure, progress, sleep=sleep)


def _rollback_to_stock(failure: str, progress: ProgressFn, *, sleep=time.sleep) -> dict:
    viable, reason = stock_viable()
    if not viable:
        health.raise_attention("handoff_stock_not_viable", f"{failure}; stock app not usable ({reason})", health.ERROR)
        raise HandoffError(f"{failure}. Chaotic is the only working app ({reason}); not rolling back")
    progress(f"{failure}; rolling back to the stock app")
    systemctl("stop", paths.SERVICE_UNIT)
    remove_flag()
    systemctl("reset-failed", paths.STOCK_SERVICE_UNIT)
    systemctl("start", paths.STOCK_SERVICE_UNIT)
    if poll(lambda: bool((_http_ok(stock_port_url()) or {}).get("ready")), 30, sleep=sleep):
        raise HandoffError(f"{failure}; rolled back to stock")
    systemctl("stop", paths.STOCK_SERVICE_UNIT)
    create_flag()
    systemctl("reset-failed", paths.SERVICE_UNIT)
    systemctl("start", paths.SERVICE_UNIT)
    health.raise_attention("handoff_failed_both", f"Chaotic: {failure}; stock rollback did not become ready",
                           health.ERROR)
    raise HandoffError("Neither app came up cleanly; Chaotic left in charge and retrying")


def handoff_stock(*, progress: ProgressFn = _noop, sleep=time.sleep) -> dict:
    _guard_real_systemd()
    viable, reason = stock_viable()
    if not viable:
        raise HandoffError(f"The JSAUX app is no longer usable ({reason}). Chaotic stays in charge.")
    with ble_lease():
        progress("stopping the Chaotic daemon")
        systemctl("stop", paths.SERVICE_UNIT)
        remove_flag()
    systemctl("reset-failed", paths.STOCK_SERVICE_UNIT)
    systemctl("start", paths.STOCK_SERVICE_UNIT)
    if poll(lambda: bool((_http_ok(stock_port_url()) or {}).get("ready")), 30, sleep=sleep):
        return {"ok": True, "owner": "stock", "message": "panel given back to the JSAUX app"}
    systemctl("stop", paths.STOCK_SERVICE_UNIT)
    create_flag()
    systemctl("reset-failed", paths.SERVICE_UNIT)
    systemctl("start", paths.SERVICE_UNIT)
    health.raise_attention("handoff_stock_failed", "stock daemon did not become ready; Chaotic restarted", health.ERROR)
    raise HandoffError("stock daemon did not become ready within 30 s; Chaotic restarted and kept the panel")


# -- Decky preflight (section 10, read-only unless backup=True) ----------------------

def backup_dir_for_today() -> Path:
    return paths.config_dir() / f"stock-settings-backup-{time.strftime('%Y-%m-%d')}"


def stock_settings_backup() -> dict:
    source = paths.stock_settings_dir()
    target = backup_dir_for_today()
    if target.exists():
        return {"created": False, "path": str(target), "note": "already backed up today"}
    if not source.is_dir():
        return {"created": False, "path": None, "note": f"no stock settings at {source}"}
    shutil.copytree(source, target, symlinks=True)
    return {"created": True, "path": str(target)}


def codex_location() -> dict:
    found = shutil.which("codex")
    resolved = str(Path(found).resolve()) if found else None
    at_risk = bool(resolved and str(paths.JSAUX_PIXEL_RUNTIME) in resolved)
    return {"codex": found, "resolved": resolved, "inside_jsaux_pixel_tree": at_risk,
            "fix": paths.PIXEL_ADOPT_CODEX_CMD if at_risk else None}


def decky_preflight() -> dict:
    from .doctor import run_checks
    owner = status()
    backups = sorted(str(p) for p in paths.config_dir().glob("stock-settings-backup-*"))
    independence = _independence_scan()
    doctor_report = run_checks(fix=False)
    checks = {
        "owner_is_chaotic": owner["owner"] == "chaotic",
        "doctor_green": doctor_report["ok"],
        "stock_settings_backup": bool(backups),
        "independent_of_homebrew": not independence["hits"],
        "codex_outside_jsaux_pixel": not codex_location()["inside_jsaux_pixel_tree"],
    }
    blocking = [k for k in ("owner_is_chaotic", "doctor_green", "stock_settings_backup", "independent_of_homebrew") if not checks[k]]
    return {"safe_to_remove_decky": not blocking, "blocking": blocking, "checks": checks, "backups": backups,
            "independence": independence, "codex": codex_location(), "owner": owner["summary"],
            "doctor_failures": [c for c in doctor_report["checks"] if not c["ok"] and c["severity"] == "error"],
            "note": "Decky is never uninstalled by Chaotic or any agent; the user runs the Decky step. "
                    "If the JSAUX Pixel app will also be removed, codex must be adopted first."}


def _independence_scan() -> dict:
    roots = [paths.app_dir() / "chaotic_eink", *paths.systemd_user_dir().glob("chaotic-eink-*"),
             *paths.bin_dir().glob("chaotic-eink*")]
    allowed = {"handoff.py", "paths.py", "doctor.py", "game.py"}  # importer source, stock_viable, retire checks
    hits = []
    for root in roots:
        files = [root] if root.is_file() else sorted(root.rglob("*.py")) if root.is_dir() else []
        for file in files:
            try:
                text = file.read_text(errors="ignore")
            except OSError:
                continue
            if "homebrew" in text and file.name not in allowed:
                hits.append(str(file))
    pid = unit_show(paths.SERVICE_UNIT, "MainPID").get("MainPID", "0")
    proc_hits = []
    if pid and pid != "0":
        for name in ("cwd", "maps"):
            with contextlib.suppress(OSError):
                target = Path(f"/proc/{pid}/{name}")
                text = os.readlink(target) if name == "cwd" else target.read_text()
                if "homebrew" in text:
                    proc_hits.append(name)
    return {"hits": hits + [f"/proc/{pid}/{n}" for n in proc_hits], "checked_pid": pid}
