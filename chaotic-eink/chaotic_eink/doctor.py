# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Health checks and self-heal actions.  Stdlib only, so it runs from the CLI,
the MCP server and the menu even when the wheel runtime is broken.

Each check returns ``{id, ok, severity, message, fixable, fixed}``.  ``--fix`` only does
the safe repairs listed in the plan; anything touching a shared global file (agent
config, hooks) is report-only with the exact command to run.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Callable

from . import agentcfg, health, paths, templating
from .fsutil import read_json

OK, WARN, ERR, INFO = "ok", "warning", "error", "info"
RETIRE_DESKTOP = ("jsaux-eink.desktop", "jsaux-eink-uninstall.desktop", "jsaux-eink-desktop.desktop",
                  "JSAUX E-INK.desktop", "jsaux-eink-display.desktop", "Install JSAUX E-INK.desktop")
RETIRE_ICONS = ("scalable/apps/jsaux-eink.svg", "256x256/apps/jsaux-eink.png")


def _check(check_id: str, ok: bool, message: str, severity: str = ERR, *, fixable: bool = False,
           fixed: bool = False, **extra) -> dict:
    return {"id": check_id, "ok": ok, "severity": OK if ok else severity, "message": message,
            "fixable": fixable and not ok, "fixed": fixed, **extra}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    from . import sysd
    try:
        return sysd.systemctl(*args, timeout=20)
    except (OSError, subprocess.TimeoutExpired, sysd.RealSystemdRefused) as error:
        return subprocess.CompletedProcess(args, 1, "", str(error))


# -- individual checks ----------------------------------------------------------------

def check_generated_files(fix: bool) -> list[dict]:
    out = []
    if not paths.templates_dir().is_dir():
        return [_check("install", False, f"not installed: {paths.templates_dir()} missing (run install.sh)")]
    install_info = read_json(paths.app_dir() / "INSTALL.json", {}) or {}
    units_present = bool(install_info.get("units")) or (paths.systemd_user_dir() / paths.SERVICE_UNIT).exists()
    expected = templating.expected_files(units=units_present)
    bad = [p for p, text in expected.items() if not p.exists() or p.read_text(errors="replace") != text]
    fixed = False
    if bad and fix:
        for path in bad:
            templating.write_file(path, expected[path])
        if any(p.parent == paths.systemd_user_dir() for p in bad):
            _systemctl("daemon-reload")
        fixed = True
    out.append(_check("generated_files", not bad or fixed,
                      "wrappers, .desktop and units match the templates" if not bad else
                      ("rewrote: " if fixed else "differ from templates: ") + ", ".join(p.name for p in bad),
                      fixable=True, fixed=fixed))
    if not units_present:
        out.append(_check("units", False, "systemd units not installed (install.sh --no-units was used)", WARN))
    return out


def check_dropin(fix: bool) -> dict:
    dropin = templating.dropin_path()
    stock_unit = _systemctl("show", paths.STOCK_SERVICE_UNIT, "-pLoadState").stdout.strip() == "LoadState=loaded"
    owner = paths.owner_flag().exists()
    if dropin.exists() and not stock_unit:
        if fix:
            dropin.unlink()
            with contextlib.suppress(OSError):
                dropin.parent.rmdir()
            _systemctl("daemon-reload")
            return _check("stock_dropin", True, "removed our drop-in left behind by the JSAUX uninstaller", fixed=True)
        return _check("stock_dropin", False, "our drop-in exists but the stock unit is gone", WARN, fixable=True)
    if owner and stock_unit and not dropin.exists():
        if fix:
            from .handoff import install_dropin
            install_dropin()
            _systemctl("daemon-reload")
            return _check("stock_dropin", True, "re-installed the stock-unit drop-in", fixed=True)
        return _check("stock_dropin", False, "Chaotic owns the panel but the stock-unit drop-in is missing",
                      ERR, fixable=True)
    if dropin.exists() and dropin.read_text() != templating.dropin_text():
        if fix:
            from .handoff import install_dropin
            install_dropin()
            return _check("stock_dropin", True, "rewrote the stock-unit drop-in", fixed=True)
        return _check("stock_dropin", False, "stock-unit drop-in differs from the template", WARN, fixable=True)
    return _check("stock_dropin", True, "drop-in state consistent")


def _manifest() -> dict[str, str]:
    out = {}
    try:
        for line in paths.pristine_manifest().read_text().splitlines():
            sha, _, rel = line.partition("  ")
            if rel:
                out[rel] = sha
    except OSError:
        pass
    return out


def check_integrity(fix: bool, fetcher: Callable | None = None) -> dict:
    manifest = _manifest()
    if not manifest:
        return _check("integrity", False, "pristine manifest missing; reinstall from the repo")
    share = paths.share_dir()
    bad = [rel for rel, sha in manifest.items() if not (share / rel).is_file() or _sha(share / rel) != sha]
    stray = paths.upstream_dir() / "py_modules"
    if stray.exists():
        bad.append("app/upstream/py_modules (must not exist)")
    if not bad:
        return _check("integrity", True, f"{len(manifest)} installed files match the pristine manifest")
    if not fix:
        return _check("integrity", False, f"{len(bad)} installed file(s) differ: {', '.join(bad[:6])}", fixable=True)
    restored, missing = [], []
    if stray.exists():
        shutil.rmtree(stray)
    try:
        archive = zipfile.ZipFile(paths.pristine_zip())
    except (OSError, zipfile.BadZipFile):
        archive = None
    for rel in bad:
        if rel.startswith("app/upstream/py_modules"):
            continue
        target = share / rel
        data = None
        if archive is not None and rel in archive.namelist():
            data = archive.read(rel)
        elif rel.startswith("wheelhouse/") and fetcher is not None:
            data = fetcher(Path(rel).name)
        if data is None or hashlib.sha256(data).hexdigest() != manifest[rel]:
            missing.append(rel)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".restore")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        restored.append(rel)
    if missing:
        repo = Path(os.environ.get("CHAOTIC_EINK_REPO", "") or paths.REPO)
        note = f"; reinstall from {repo}" if (repo / "install.sh").exists() else "; repo not available"
        return _check("integrity", False, f"restored {len(restored)}, could not restore {missing[:6]}{note}", fixed=bool(restored))
    return _check("integrity", True, f"restored {len(restored)} file(s) from pristine.zip", fixed=True)


def _pypi_wheel_fetcher(filename: str) -> bytes | None:
    from .wheel_fetch import FetchError, PackageIndex, parse_wheel_filename
    try:
        index = PackageIndex()
        name = parse_wheel_filename(filename).name
        for files in index.release_files(name).values():
            for release in files:
                if release.filename == filename:
                    return index._get(release.url)
    except (FetchError, ValueError):
        return None
    return None


def check_runtime(fix: bool) -> list[dict]:
    from . import runtime
    out = []
    abi = "cp%d%d" % __import__("sys").version_info[:2]
    try:
        sel = runtime.select_offline(abi)
    except runtime.RuntimeUnavailable as error:
        return [_check("runtime", False, error.reason)]
    site = runtime.current_site(abi)
    stamp_ok = site is not None and runtime.site_stamp(site) == sel.stamp()
    failed = list(paths.runtime_dir().glob(f"failed-{abi}-*")) if paths.runtime_dir().exists() else []
    if fix and (not stamp_ok or failed):
        for marker in failed:
            marker.unlink(missing_ok=True)
        try:
            result = runtime.ensure_system_site(__import__("sys").executable, abi, force_slow=not stamp_ok)
            return [_check("runtime", True, f"site rebuilt: {result.site.name}", fixed=True)]
        except runtime.RuntimeUnavailable as error:
            return [_check("runtime", False, f"rebuild failed: {error.reason}")]
    if failed:
        out.append(_check("runtime", False, "system ladder failed earlier; the daemon runs on the private Python",
                          WARN, fixable=True))
    elif not stamp_ok:
        out.append(_check("runtime", False, f"no current site for {abi} (built on first daemon start)", WARN, fixable=True))
    else:
        out.append(_check("runtime", True, f"site {site.name} is current for {abi}"))
    if sel.degraded():
        out.append(_check("runtime_variants", False, "running without native accelerators: " + ", ".join(sel.degraded()),
                          WARN, fixable=True))
    report = read_json(paths.next_abi_report(), None)
    if report:
        unresolved = [p["name"] for p in report.get("packages", []) if p.get("variant") == "UNRESOLVED"]
        out.append(_check("next_abi", not unresolved,
                          f"{report.get('abi')}: " + ("all packages resolvable" if not unresolved else
                                                      "UNRESOLVED " + ", ".join(unresolved)), INFO))
    private = runtime.private_interpreter()
    config = read_json(paths.chaotic_config_file(), {}) or {}
    if config.get("private_python", "auto") == "off":
        out.append(_check("private_python", True, "private Python disabled by config"))
    else:
        out.append(_check("private_python", private is not None,
                          f"private Python present: {private}" if private else
                          "private Python not prefetched yet (maint fetches it; or doctor --prefetch-private-python)",
                          WARN, fixable=True))
    return out


def check_fonts() -> list[dict]:
    from .fonts import status
    info = status()
    missing = [n for n, ok in info["vendored"].items() if not ok]
    out = [_check("fonts", not missing, "vendored fonts present" if not missing else f"missing: {missing}",
                  fixable=True)]
    out.append(_check("fonts_cjk", info["system_cjk"], "system Noto CJK present" if info["system_cjk"] else
                      "system Noto CJK missing: CJK agent text falls back to Noto Sans", WARN))
    return out


def check_upstream() -> dict:
    doc = read_json(paths.upstream_dir() / "UPSTREAM.json", None)
    if not doc:
        return _check("upstream", False, "UPSTREAM.json missing")
    bad = [rel for rel, sha in doc.get("files", {}).items()
           if not (paths.upstream_dir() / rel).is_file() or _sha(paths.upstream_dir() / rel) != sha]
    return _check("upstream", not bad, f"upstream V{doc.get('version')} pristine" if not bad else
                  f"upstream files modified: {bad[:6]}", fixable=True)


def check_daemon() -> list[dict]:
    from .client import Client, DaemonUnavailable, RpcError
    owner = paths.owner_flag().exists()
    client = Client(timeout=3)
    try:
        info = client.health()
    except (DaemonUnavailable, RpcError, ValueError) as error:
        return [_check("daemon", not owner, f"daemon not reachable ({error})" if owner else
                       "daemon not running (Chaotic does not own the panel: expected)", ERR if owner else INFO)]
    out = [_check("daemon", bool(info.get("ready")), f"daemon pid {info.get('pid')} ready={info.get('ready')}"
                  f" connected={info.get('connected')} standby={info.get('standby')}")]
    try:
        detail = client.rpc("chaotic_info", timeout=5)
        leaks = [p for p in detail.get("sys_path", []) if "site-packages" in p or p.endswith("/chaotic_eink")]
        out.append(_check("sys_path", not leaks, "no OS site-packages on the daemon's sys.path" if not leaks else
                          f"unexpected sys.path entries: {leaks}"))
    except (DaemonUnavailable, RpcError):
        pass
    return out


def check_ownership() -> dict:
    from .handoff import status
    state = status()
    return _check("ownership", not state["conflicts"], state["summary"] if not state["conflicts"] else
                  "; ".join(state["conflicts"]), ERR, owner=state["owner"])


def check_foreground_token() -> dict:
    from .handoff import _pid_alive, priority_path
    data = read_json(priority_path(), None)
    if not isinstance(data, dict):
        return _check("ble_priority_token", True, "no foreground Bluetooth token")
    remaining = float(data.get("expires_at") or 0) - time.time()
    if remaining <= 0:
        return _check("ble_priority_token", True, "foreground token expired")
    pid = data.get("pid")
    if pid is not None and not _pid_alive(pid):
        return _check("ble_priority_token", False, f"token from a dead process ({data.get('source')}) expires in "
                      f"{int(remaining)}s; nothing to fix", INFO)
    return _check("ble_priority_token", True, f"token held by {data.get('source')} for {int(remaining)}s")


def check_stock(fix: bool, retire: bool, icons: bool) -> dict:
    from .handoff import stock_viable
    loaded = _systemctl("show", paths.STOCK_SERVICE_UNIT, "-pLoadState").stdout.strip() == "LoadState=loaded"
    if not loaded:
        return _check("stock_app", True, "stock unit not installed")
    viable, reason = stock_viable()
    if viable:
        return _check("stock_app", True, "stock JSAUX app viable (handoff stock possible)")
    if fix and retire and reason == "missing files":
        moved = retire_stock(icons=icons)
        return _check("stock_app", True, f"retired dead stock app: {', '.join(moved) or 'nothing to move'}", fixed=True)
    hint = " (doctor --fix --retire-stock parks the orphaned launchers)" if reason == "missing files" else ""
    return _check("stock_app", False, f"stock app not viable: {reason}{hint}", WARN, fixable=reason == "missing files")


def retire_stock(*, icons: bool) -> list[str]:
    target = paths.config_dir() / "retired-stock"
    target.mkdir(parents=True, exist_ok=True)
    moved = []
    _systemctl("disable", paths.STOCK_SERVICE_UNIT)
    candidates = [paths.applications_dir() / n for n in RETIRE_DESKTOP] + [paths.desktop_dir() / "JSAUX E-INK.desktop"]
    if icons:
        candidates += [paths.icons_dir() / rel for rel in RETIRE_ICONS]
    for path in candidates:
        if path.exists():
            shutil.move(str(path), str(target / path.name))
            moved.append(path.name)
    dropin = templating.dropin_path()
    if dropin.exists():
        dropin.unlink()
        with contextlib.suppress(OSError):
            dropin.parent.rmdir()
        moved.append("drop-in removed")
    _systemctl("daemon-reload")
    return moved


def check_bluetooth() -> dict:
    if os.environ.get("CHAOTIC_EINK_SKIP_BLUETOOTH_CHECK") == "1" or not shutil.which("bluetoothctl"):
        return _check("bluetooth", True, "bluetooth check skipped")
    try:
        out = subprocess.run(["bluetoothctl", "show"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return _check("bluetooth", False, "bluetoothctl show failed", WARN)
    powered = "Powered: yes" in out
    return _check("bluetooth", powered, "adapter powered" if powered else "no powered Bluetooth adapter", WARN)


def check_tkinter() -> dict:
    try:
        proc = subprocess.run(["/usr/bin/python3", "-S", "-c", "import tkinter"], capture_output=True, timeout=10)
        ok = proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    return _check("tkinter", ok, "tkinter importable" if ok else "tkinter missing: menu and full app cannot open "
                  "(daemon, CLI and MCP are fine)", WARN)


def check_agents() -> list[dict]:
    status = agentcfg.mcp_status()
    out = []
    for client in ("claude", "codex"):
        entry = status[client]
        ok = entry["registered"] and entry["permission_level"] != "none"
        out.append(_check(f"mcp_{client}", ok, f"{client}: registered, permission level {entry['permission_level']}"
                          if entry["registered"] else f"{client}: not registered; run `{status['register_command']}`",
                          WARN))
    hooks = agentcfg.hooks_status()
    out.append(_check("hooks", hooks["claude"]["installed"] or "installed" in hooks["codex"]["state"],
                      f"claude hooks: {'installed' if hooks['claude']['installed'] else 'not installed'}; "
                      f"codex hooks: {hooks['codex']['state']}", INFO))
    from .handoff import codex_location
    codex = codex_location()
    out.append(_check("codex_location", not codex["inside_jsaux_pixel_tree"],
                      f"codex at {codex['resolved'] or 'not found'}" if not codex["inside_jsaux_pixel_tree"] else
                      f"Codex lives inside the JSAUX Pixel app and disappears if it is uninstalled; run "
                      f"`{paths.PIXEL_ADOPT_CODEX_CMD}`", WARN))
    return out


def check_controller() -> dict:
    nodes = []
    with contextlib.suppress(OSError):
        text = Path("/proc/bus/input/devices").read_text()
        for block in text.split("\n\n"):
            if 'Name="Microsoft X-Box 360 pad' in block:
                for token in block.split():
                    if token.startswith("event"):
                        nodes.append(f"/dev/input/{token}")
    readable = [n for n in nodes if os.access(n, os.R_OK)]
    if not nodes:
        return _check("controller_input", True, "no X-Box pad device right now (Steam Input creates one when needed)", INFO)
    return _check("controller_input", bool(readable), f"{len(readable)}/{len(nodes)} pad event nodes readable"
                  if readable else "pad event nodes not readable: the menu runs in keyboard mode; apply the Steam "
                  "Input keyboard template", WARN)


def check_linger() -> dict:
    try:
        out = subprocess.run(["loginctl", "show-user", os.environ.get("USER", "deck"), "-pLinger"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    return _check("linger", True, f"{out or 'Linger=unknown'} (panel updates need a logged-in session unless linger=yes)")


# -- entry points -------------------------------------------------------------------------

def run_checks(*, fix: bool = False, retire_stock_flag: bool = False, icons: bool = False,
               quick: bool = False) -> dict:
    checks: list[dict] = []
    checks += check_generated_files(fix)
    checks.append(check_dropin(fix))
    checks.append(check_integrity(fix, _pypi_wheel_fetcher if fix else None))
    checks.append(check_upstream())
    checks += check_fonts()
    checks += check_runtime(fix)
    checks += check_daemon()
    checks.append(check_ownership())
    checks.append(check_foreground_token())
    checks.append(check_stock(fix, retire_stock_flag, icons))
    if not quick:
        checks.append(check_bluetooth())
        checks.append(check_tkinter())
        checks.append(check_controller())
        checks.append(check_linger())
    checks += check_agents()
    attention = health.read().get("attention", [])
    errors = [c for c in checks if not c["ok"] and c["severity"] == ERR]
    report = {"ok": not errors, "checks": checks, "attention": attention,
              "summary": f"{sum(c['ok'] for c in checks)}/{len(checks)} checks ok"
                         + (f"; {len(errors)} error(s)" if errors else "")}
    with contextlib.suppress(OSError, TimeoutError):
        health.set_section("doctor", {"ok": report["ok"], "summary": report["summary"],
                                      "failing": [c["id"] for c in checks if not c["ok"]]})
    return report


async def daemon_checks(core, *, fix: bool = False) -> dict:
    import sys
    leaks = [p for p in sys.path if "site-packages" in p]
    checks = [
        _check("transport", True, f"transport mode {core.transport.mode}"),
        _check("standby", not core.standby, core.standby_reason or "not in standby", WARN),
        _check("connected", bool(core._device_connected), "panel connected" if core._device_connected else
               "panel not connected", WARN),
        _check("sys_path", not leaks, "no OS site-packages on sys.path" if not leaks else f"leaks: {leaks}"),
        _check("rendering", core._ensure_rendering_ready(), "Pillow ready"),
    ]
    if fix and not core._device_connected:
        core.watchdog_check()
        checks.append(_check("reconnect", True, "reconnect task started", fixed=True))
    return {"ok": all(c["ok"] or c["severity"] != ERR for c in checks), "checks": checks}


def format_report(report: dict) -> str:
    marks = {OK: "ok  ", WARN: "WARN", ERR: "FAIL", INFO: "info"}
    lines = [f"{marks.get(c['severity'], '?   ')} {c['id']:<20} {c['message']}"
             + (" [fixed]" if c.get("fixed") else "") for c in report["checks"]]
    for item in report.get("attention", []):
        lines.append(f"ATTN {item.get('code', ''):<20} {item.get('message', '')}")
    lines.append(report["summary"])
    return "\n".join(lines)


def maint(progress: Callable[[str], None] = lambda m: None) -> dict:
    """What the weekly timer runs: upstream check, next-ABI prefetch + rehearsal,
    private-Python prefetch, wrapper heal, site GC.  Raises attention items only."""
    from . import runtime
    from .tools import upstream_sync
    result: dict = {}
    progress("wrapper check")
    result["wrappers_fixed"] = templating.heal_wrappers()
    progress("upstream check")
    try:
        check = upstream_sync.check()
        result["upstream"] = check
        if check.get("status") == "changed":
            health.raise_attention("upstream_update", f"JSAUX upstream changed: offered V{check.get('offered')}, "
                                   f"mirror {check.get('mirror_head')}", health.INFO)
    except Exception as error:  # noqa: BLE001
        result["upstream"] = {"status": "error", "reason": str(error)}
    progress("next-ABI prefetch")
    try:
        result["next_abi"] = runtime.prefetch_next_abi()
    except Exception as error:  # noqa: BLE001
        result["next_abi"] = {"error": str(error)}
    progress("degraded-site rehearsal")
    try:
        result["rehearsal"] = runtime.degraded_rehearsal()
    except Exception as error:  # noqa: BLE001
        result["rehearsal"] = {"error": str(error)}
    config = read_json(paths.chaotic_config_file(), {}) or {}
    if config.get("private_python", "auto") != "off":
        progress("private Python")
        try:
            interp = runtime.private_interpreter() or runtime.fetch_private_python()
            proc = subprocess.run([str(interp), "-S", "-c", "import sys; print(sys.version)"], capture_output=True,
                                  text=True, timeout=30)
            result["private_python"] = {"path": str(interp), "starts": proc.returncode == 0}
        except Exception as error:  # noqa: BLE001
            result["private_python"] = {"error": str(error)}
    progress("site GC")
    result["gc"] = runtime.gc_sites()
    return result


def as_json(report: dict) -> str:
    return json.dumps(report, indent=1, default=str)
