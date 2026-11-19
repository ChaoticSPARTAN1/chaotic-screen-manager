# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Health checks after installs and OS updates. Reports; heals only our own files.

In-service tier: file parsing, /proc and sysfs reads, ``systemctl --user is-*``. Nothing
heavy runs inside the daemon. Registration and hooks are only *reported* here; changing
them is ``chaotic-pixel register`` / ``hooks install`` (run them yourself).
"""

from __future__ import annotations

import ctypes.util
import os
import shutil
import sys
import time
from ..api.client import get_json_or_none
from pathlib import Path

from ..paths import OUR_UNIT
from ..protocol import discovery
from .fsutil import read_json, write_json


def daemon_get(paths, path: str, timeout: float = 1.5):
    return get_json_or_none(f"{paths.base_url}{path}", timeout)


def os_release() -> dict:
    out = {}
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            k, _, v = line.partition("=")
            out[k] = v.strip('"')
    except OSError:
        pass
    return {"VERSION_ID": out.get("VERSION_ID"), "BUILD_ID": out.get("BUILD_ID")}


def os_changed(paths) -> bool:
    """True when /etc/os-release BUILD_ID/VERSION_ID differs from the last doctor run's record."""
    seen = read_json(paths.state_dir / "os-release.seen", None)
    return bool(seen) and seen != os_release()


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def add(self, cid: str, level: str, message: str, **extra) -> None:
        self.checks.append({"id": cid, "level": level, "message": message, **extra})

    def as_dict(self) -> dict:
        crit = [c for c in self.checks if c["level"] == "critical"]
        warn = [c for c in self.checks if c["level"] == "warning"]
        return {"checks": self.checks, "critical": crit, "warnings": warn, "ok": not crit,
                "summary": f"{len(crit)} critical, {len(warn)} warning(s), {len(self.checks)} checks",
                "at": time.time()}


# ---------------------------------------------------------------- interpreter / runtime helpers
def runtime_lock(paths) -> dict:
    """Values of the python-runtime.lock the bootstrap uses ($CHAOTIC_PIXEL_RUNTIME_LOCK, else the
    installed copy, else the checkout's): URL, SHA256, VERSION."""
    override = os.environ.get("CHAOTIC_PIXEL_RUNTIME_LOCK")
    for f in ([Path(override)] if override else []) + [paths.data_dir / "runtime/python-runtime.lock",
              Path(__file__).resolve().parents[3] / "install/python-runtime.lock"]:
        try:
            out = {}
            for line in f.read_text().splitlines():
                k, sep, v = line.partition("=")
                if sep and not k.startswith("#"):
                    out[k.strip()] = v.strip()
            return out
        except OSError:
            continue
    return {}


def private_runtime_state(paths) -> dict:
    """missing / ok / version_mismatch (stamp written by bootstrap-python.sh) / unstamped."""
    py = paths.data_dir / "runtime/python/bin/python3"
    stamp = paths.data_dir / "runtime/python/.chaotic-runtime"
    want = runtime_lock(paths).get("SHA256")
    if not os.access(py, os.X_OK):
        return {"state": "missing", "python": str(py), "want_sha256": want}
    try:
        got = dict(l.split("=", 1) for l in stamp.read_text().splitlines() if "=" in l).get("SHA256")
    except OSError:
        return {"state": "unstamped", "python": str(py), "want_sha256": want}
    return {"state": "ok" if not want or got == want else "version_mismatch", "python": str(py),
            "have_sha256": got, "want_sha256": want}


def interpreter_cache_files(paths) -> list[Path]:
    """Where the launcher keeps its interpreter choice ($XDG_RUNTIME_DIR first, ~/.cache fallback)."""
    if paths.dev:
        return [paths.cache_dir / "python"]
    return [paths.runtime_dir / "python", paths.home / ".cache/chaotic-pixel/python"]


def _cache_key(py: str) -> str | None:
    try:
        st = os.stat(py)
    except OSError:
        return None
    return f"{os_release().get('BUILD_ID') or ''}:{st.st_ino}:{int(st.st_mtime)}"


def stale_interpreter_caches(paths) -> list[dict]:
    stale = []
    for f in interpreter_cache_files(paths):
        try:
            lines = f.read_text().splitlines()
        except OSError:
            continue
        py, key = (lines + ["", ""])[:2]
        if not py or not os.access(py, os.X_OK):
            stale.append({"file": str(f), "python": py, "reason": "interpreter missing"})
        elif _cache_key(py) != key:
            stale.append({"file": str(f), "python": py, "reason": "key changed (OS update or new interpreter)"})
    return stale


def heal(paths, runner, rep: dict, network: bool = True) -> list[dict]:
    """Heals for our own files only: stale interpreter cache, stale BROKEN marker, and the
    private runtime (bootstrap re-run; network). Never touches anything outside our dirs."""
    done = []
    ids = {c["id"] for c in rep.get("checks", [])}
    for c in stale_interpreter_caches(paths):
        try:
            Path(c["file"]).unlink()
            done.append({"heal": "interpreter_cache_removed", **c})
        except OSError as exc:
            done.append({"heal": "interpreter_cache_remove_failed", "file": c["file"], "error": str(exc)})
    broken = paths.state_dir / "BROKEN"
    if broken.exists():
        try:
            broken.unlink()
            done.append({"heal": "broken_marker_removed", "file": str(broken),
                         "reason": f"a working interpreter runs this heal ({sys.executable})"})
        except OSError as exc:
            done.append({"heal": "broken_marker_remove_failed", "error": str(exc)})
    if "private_runtime" in ids and private_runtime_state(paths)["state"] != "ok":
        if not network or os.environ.get("CHAOTIC_PIXEL_NO_NETWORK"):
            done.append({"heal": "runtime_bootstrap_skipped", "reason": "network disabled"})
        else:
            r = run_bootstrap(paths, runner)
            done.append({"heal": "runtime_bootstrap", "ok": r["ok"], "output": r["output"][-600:]})
    return done


def run_bootstrap(paths, runner, timeout: float = 600) -> dict:
    """Run the shell bootstrap for the pinned private CPython against *these* paths."""
    script = paths.bin_dir / "chaotic-pixel-bootstrap-python"
    if not script.exists():
        script = Path(__file__).resolve().parents[3] / "install/bootstrap-python.sh"
    env = {"HOME": str(paths.home), "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
           "CHAOTIC_PIXEL_DATA": str(paths.data_dir), "CHAOTIC_PIXEL_STATE": str(paths.state_dir)}
    for k in ("XDG_RUNTIME_DIR", "CHAOTIC_PIXEL_RUNTIME_TARBALL", "CHAOTIC_PIXEL_RUNTIME_SHA256",
              "CHAOTIC_PIXEL_RUNTIME_LOCK", "https_proxy", "HTTPS_PROXY"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    r = runner.run(["/bin/sh", str(script)], timeout=timeout, env=env)
    return {"ok": r.ok, "script": str(script), "output": (r.text + r.err).strip()}


def run(paths, runner, owner=None, full: bool = True, write: bool = True, in_service: bool = False,
        connected: bool | None = None) -> dict:
    """``in_service``: called from inside the daemon (no HTTP to ourselves; pass ``connected``)."""
    from ..core.owner import OwnerManager
    from ..integrations import agent_config, system
    from ..ops.agents import codex_candidates_list

    owner = owner or OwnerManager(paths, runner)
    r = Report()

    # interpreter + install layout
    r.add("interpreter", "ok", f"{sys.executable} {sys.version.split()[0]}")
    prt = private_runtime_state(paths)
    msg = {"ok": "private CPython present (pinned version)",
           "missing": "private runtime missing (system Python in use); install it: chaotic-pixel runtime_bootstrap "
                      "--confirm (or doctor --heal)",
           "version_mismatch": "private CPython is not the version pinned in python-runtime.lock; doctor --heal "
                               "re-runs the bootstrap",
           "unstamped": "private CPython present but has no version stamp (installed by an older bootstrap); "
                        "doctor --heal re-installs the pinned one"}[prt["state"]]
    r.add("private_runtime", "ok" if prt["state"] == "ok" else "warning", msg, **prt)
    for c in stale_interpreter_caches(paths):
        r.add("interpreter_cache", "warning", f"stale interpreter cache {c['file']} ({c['reason']}); the launcher "
                                              "re-probes, doctor --heal deletes it", **c)
    broken = paths.state_dir / "BROKEN"
    if broken.exists():
        try:
            when = broken.read_text().strip()
        except OSError:
            when = "?"
        r.add("broken_marker", "warning", f"BROKEN marker from {when}: the launcher once found no working Python. "
                                          f"One works now ({sys.executable}), so the marker is stale; doctor --heal "
                                          "removes it", file=str(broken))
    if not paths.dev:
        cur = paths.app_dir / "current"
        r.add("app_current", "ok" if (cur / "src/main.py").exists() else "warning",
              f"{cur} -> {os.path.realpath(cur)}" if cur.exists() else f"{cur} missing (not installed)")
        unit = paths.systemd_user_dir / OUR_UNIT
        r.add("unit_file", "ok" if unit.exists() else "warning", str(unit) + ("" if unit.exists() else " missing"))
        for name in ("chaotic-pixel", "chaotic-pixel-app", "chaotic-pixel-bootstrap-python"):
            p = paths.bin_dir / name
            r.add(f"launcher_{name}", "ok" if os.access(p, os.X_OK) else "warning",
                  str(p) + ("" if os.access(p, os.X_OK) else " missing or not executable"))

    # os update detection
    seen_file = paths.state_dir / "os-release.seen"
    rel = os_release()
    seen = read_json(seen_file, None)
    if seen and seen != rel:
        r.add("os_update", "info", f"OS changed {seen} -> {rel}: " + ("full checks ran" if full else "quick checks"))
    if write:
        write_json(seen_file, rel)

    # device access
    devs = discovery.list_allowlisted()
    if not devs:
        r.add("serial_device", "warning", "no allowlisted panel found in sysfs (unplugged?)")
    for d in devs:
        rw = os.access(d.device, os.R_OK | os.W_OK)
        r.add("serial_access", "ok" if rw else "critical",
              f"{d.device} {d.as_dict()['usb_id']} bus {d.bus_port}: " +
              ("read/write OK (uaccess ACL)" if rw else "no read/write access: the uaccess tag is missing; udev heal "
               "is a later item (manual step, see SETUP.md)"))

    # ownership
    o = owner.owner()
    if connected is None:
        status = daemon_get(paths, "/v1/status")
        connected = bool(status and status.get("connected"))
    r.add("owner", "ok", f"owner={o.get('owner')}")
    if o.get("owner") == "chaotic":
        if not owner.marker_valid():
            r.add("owner_marker", "critical", "owner_chaotic_marker_invalid: run `chaotic-pixel takeover --confirm`")
        conflict = owner.check_conflict(connected)
        if conflict:
            r.add("owner_conflict", "critical", conflict)
        dl = system.decky_state(paths, runner)
        if dl["plugin_loader_active"] == "active":
            r.add("decky_active", "warning", "plugin_loader is active while Chaotic owns the panel (root-run plugin "
                                            "code with direct serial writers)")
    holders = owner.holders()
    if holders["holders"]:
        lvl = "critical" if o.get("owner") == "chaotic" and not connected else "info"
        r.add("tty_holders", lvl, f"tty held by {holders['holders']}")
    if holders["unknown"]:
        r.add("tty_unknown_holders", "info", f"{len(holders['unknown'])} user-space process(es) of another uid could "
                                             "hold the tty (fd dir unreadable; kernel threads excluded)",
              processes=holders["unknown"])
    viable = owner.stock_viable()
    r.add("stock_fallback", "ok" if viable["viable"] else "warning",
          "stock fallback viable" if viable["viable"] else "stock fallback is not usable: " + "; ".join(viable["reasons"]),
          note=viable.get("note"))

    # daemon
    if in_service:
        r.add("daemon_http", "ok", "run inside the daemon")
    else:
        health = daemon_get(paths, "/health")
        r.add("daemon_http", "ok" if health else "warning",
              f"daemon answers on {paths.base_url}" if health else f"daemon not reachable on {paths.base_url}")

    # optional tools
    for tool in ("ffmpeg", "rsvg-convert", "qml6", "gdbus", "systemd-inhibit", "systemd-run", "kscreen-doctor"):
        r.add(f"tool_{tool}", "ok" if shutil.which(tool) else "info",
              f"{tool} {'found' if shutil.which(tool) else 'missing (fallback in use)'}")
    for lib in ("xcb", "xcb-present", "xcb-res"):
        found = ctypes.util.find_library(lib)
        r.add(f"lib_{lib}", "ok" if found else "info", f"lib{lib}: {found or 'missing'}")

    if full:
        reg = agent_config.mcp_register_status(paths)
        for client in ("claude", "codex"):
            st = reg[client]
            r.add(f"mcp_{client}", "ok" if st["registered"] else "info",
                  f"{client}: " + ("registered, permissions " + str(st["permission_mode"]) if st["registered"]
                                   else "not registered (chaotic-pixel register)"))
        hs = agent_config.hooks_status(paths)
        for client in ("claude", "codex"):
            st = hs[client]
            if st["wrong_target"]:
                r.add(f"hooks_{client}_wrong_target", "warning", f"wrong-target hook entries in {st['file']}: "
                                                                 f"{st['wrong_target']}")
            r.add(f"hooks_{client}", "ok" if st["installed"] else "info",
                  f"{client} hooks " + ("installed" if st["installed"] else "not installed"))
        trust = hs["codex"]["trust"]
        if trust.get("state") not in ("not_installed", "trusted"):
            r.add("codex_hook_trust", "warning", f"Codex hooks {trust['state']}: {trust.get('instruction')}")
        cands = codex_candidates_list(paths)
        link = paths.home / ".local/bin/codex"
        real = os.path.realpath(link)
        if real.startswith(str(paths.stock_runtime)):
            r.add("codex_link", "warning", "~/.local/bin/codex lives inside the JSAUX runtime; uninstalling JSAUX "
                                           "PIXEL removes it (chaotic-pixel adopt-codex)")
        elif any(c["kind"] == "vendored" for c in cands) and not real.startswith(str(paths.vendor_dir)):
            r.add("codex_link", "warning", "~/.local/bin/codex no longer points at the adopted copy (Studio "
                                           "re-pointed it?); run adopt-codex again")
        mg = system.mangoapp_status(paths, runner)
        r.add("mangoapp", "warning" if mg["problems"] else "ok",
              "; ".join(mg["problems"]) if mg["problems"] else "mangoapp override consistent with SteamOS")
        roots = []
        for base in (paths.home / ".local", paths.home / ".config"):
            for p in (base / "lib", base / "bin/jsaux-mangoapp.py", base / "bin/jsaux-matrix-power.py",
                      base / "plasma-workspace"):
                try:
                    if p.exists() and p.stat().st_uid == 0:
                        roots.append(str(p))
                except OSError:
                    pass
        if roots:
            r.add("root_owned", "info", "root-owned paths in $HOME (left by the pkexec V1.3 installer); Chaotic "
                                        "never writes there", paths=roots)
    rep = r.as_dict()
    if write:
        try:
            write_json(paths.doctor_file, rep)
        except OSError:
            pass
    return rep

