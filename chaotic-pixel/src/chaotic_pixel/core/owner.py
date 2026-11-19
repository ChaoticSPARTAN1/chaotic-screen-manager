# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Who drives the panel: Chaotic Pixel or the stock JSAUX daemon.

Rules: the serial port is opened only when
  1. owner.json says "chaotic" AND takeover.marker == sha256(nonce + /etc/machine-id),
  2. jsaux-matrix-hub is neither active nor activating and no jsaux-matrix-da* process runs,
  3. no other process holds the tty (fd scan) and no live foreign lock file exists,
  4. open + TIOCEXCL succeed (serial_posix).
All writes of owner.json, the marker and handback.pending happen in this module.

A dev instance (CHAOTIC_PIXEL_HOME set) never talks to the real systemd about the stock
unit (it uses :class:`DevSystemd`) and refuses every tty path that is not a pty.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import time
from ..api.client import get_json_or_none
from dataclasses import dataclass, field
from pathlib import Path

from ..paths import OUR_UNIT, STOCK_UNIT, Paths
from ..protocol import discovery, lockfile
from ..protocol.transport import UsbSerialTransport
from ..data import procscan
from . import log
from .fsutil import read_json, sha256_file, write_json
from .registry import OpError

LOG = log.get("owner")
STOCK_PORT = 39052
DEV_STOCK_PORT = 39159   # a dev instance must never mistake the real stock daemon for "its" stock


def default_stock_port(dev: bool) -> int:
    env = os.environ.get("CHAOTIC_PIXEL_STOCK_PORT")
    return int(env) if env else (DEV_STOCK_PORT if dev else STOCK_PORT)
STOCK_PROC_PREFIX = "jsaux-matrix-da"


# ---------------------------------------------------------------- systemd access
class Systemd:
    """``systemctl --user`` through the runner. Only this class touches unit state."""

    def __init__(self, runner) -> None:
        self.runner = runner

    def _ctl(self, *args, timeout=20.0):
        return self.runner.run(["systemctl", "--user", *args], timeout=timeout)

    def is_active(self, unit: str) -> str:
        return self._ctl("is-active", unit, timeout=5).text.strip() or "unknown"

    def is_enabled(self, unit: str) -> str:
        return self._ctl("is-enabled", unit, timeout=5).text.strip() or "unknown"

    def exists(self, unit: str) -> bool:
        return self._ctl("cat", unit, timeout=5).ok

    def start(self, unit: str):
        return self._ctl("start", unit)

    def stop(self, unit: str):
        return self._ctl("stop", unit)

    def enable(self, unit: str):
        return self._ctl("enable", unit)

    def disable_now(self, unit: str):
        return self._ctl("disable", "--now", unit)


@dataclass
class DevSystemd:
    """In-memory stand-in used by dev instances and tests; never touches real units."""

    units: dict = field(default_factory=lambda: {STOCK_UNIT: {"active": "inactive", "enabled": "disabled"},
                                                 OUR_UNIT: {"active": "active", "enabled": "enabled"}})
    calls: list = field(default_factory=list)
    on_start: dict = field(default_factory=dict)   # unit -> callable run when started
    simulate_process: bool = True                  # active stock unit implies a stock process

    def is_active(self, unit):
        return self.units.get(unit, {}).get("active", "inactive")

    def is_enabled(self, unit):
        return self.units.get(unit, {}).get("enabled", "not-found")

    def exists(self, unit):
        return unit in self.units

    def _set(self, unit, **kw):
        self.units.setdefault(unit, {"active": "inactive", "enabled": "disabled"}).update(kw)

    def start(self, unit):
        self.calls.append(("start", unit))
        self._set(unit, active="active")
        if unit in self.on_start:
            self.on_start[unit]()

    def stop(self, unit):
        self.calls.append(("stop", unit))
        self._set(unit, active="inactive")

    def enable(self, unit):
        self.calls.append(("enable", unit))
        self._set(unit, enabled="enabled")

    def disable_now(self, unit):
        self.calls.append(("disable --now", unit))
        self._set(unit, enabled="disabled", active="inactive")


# ---------------------------------------------------------------- stock HTTP (read-only)
def stock_get(path: str, port: int, timeout: float = 2.0):
    return get_json_or_none(f"http://127.0.0.1:{port}{path}", timeout)


def stock_connected(port: int) -> tuple[bool, dict | None]:
    health = stock_get("/health", port)
    if not (isinstance(health, dict) and health.get("ok")):
        return False, None
    dev = stock_get("/v1/device", port)
    return bool(isinstance(dev, dict) and dev.get("connected")), dev


# ---------------------------------------------------------------- the manager
class OwnerManager:
    def __init__(self, paths: Paths, runner, systemd=None, port_device: str | None = None,
                 stock_port: int | None = None, proc: str = "/proc", sys_root: str = "/sys",
                 lock_dir: str | None = None, sleep=time.sleep) -> None:
        self.paths = paths
        self.runner = runner
        self.systemd = systemd if systemd is not None else (DevSystemd() if paths.dev else Systemd(runner))
        self.port_device = port_device
        self.stock_port = stock_port if stock_port is not None else default_stock_port(paths.dev)
        self.proc = proc
        self.sys_root = sys_root
        self.lock_dir = lock_dir
        self.sleep = sleep
        self.lock: lockfile.SerialLock | None = None
        self.conflict: str | None = None
        self.unknown_holders: list = []
        self.lock_events: list[str] = []

    # ---- state files ----------------------------------------------------------------
    def owner(self) -> dict:
        data = read_json(self.paths.owner_file, None)
        return data if isinstance(data, dict) else {"owner": "stock"}

    def machine_id(self) -> str:
        try:
            return Path(os.environ.get("CHAOTIC_PIXEL_MACHINE_ID_FILE", "/etc/machine-id")).read_text().strip()
        except OSError:
            return ""

    def _marker_for(self, nonce: str) -> str:
        return hashlib.sha256((nonce + self.machine_id()).encode()).hexdigest()

    def marker_valid(self) -> bool:
        o = self.owner()
        nonce = (o.get("takeover") or {}).get("nonce")
        try:
            marker = self.paths.marker_file.read_text().strip()
        except OSError:
            return False
        return bool(nonce) and secrets.compare_digest(marker, self._marker_for(nonce))

    def _write_owner_chaotic(self, stock_info: dict) -> None:
        nonce = secrets.token_hex(16)
        dev = self.device() or {}
        data = {"owner": "chaotic", "takeover": {"at": time.time(), "nonce": nonce,
                                                 "usb_id": dev.get("usb_id"), "bus_port": dev.get("bus_port"),
                                                 **stock_info}}
        write_json(self.paths.owner_file, data)
        self.paths.marker_file.write_text(self._marker_for(nonce) + "\n")

    def _write_owner_stock(self) -> None:
        prev = self.owner().get("takeover") or {}
        write_json(self.paths.owner_file, {"owner": "stock", "stock_version": prev.get("stock_version"),
                                           "handed_back_at": time.time()})
        for p in (self.paths.marker_file, self.paths.handback_pending):
            try:
                p.unlink()
            except FileNotFoundError:
                pass

    # ---- stock facts ------------------------------------------------------------------
    def stock_version(self) -> str | None:
        rel = read_json(self.paths.stock_release_json, None)
        if isinstance(rel, dict):
            v = rel.get("version") or rel.get("releaseVersion")
            b = rel.get("build") or rel.get("buildId")
            return " ".join(str(x) for x in (v, b) if x) or None
        return None

    def stock_unit_hash(self) -> str | None:
        files = [self.paths.stock_unit_file] + sorted(self.paths.stock_unit_file.parent.glob(STOCK_UNIT + ".d/*.conf"))
        h = hashlib.sha256()
        found = False
        for f in files:
            if f.exists():
                found = True
                h.update(f.name.encode() + sha256_file(f).encode())
        return h.hexdigest() if found else None

    def stock_processes(self) -> list[int]:
        if isinstance(self.systemd, DevSystemd):
            # dev/test: the simulated stock "process" exists exactly while its unit is active
            return [-1] if self.systemd.is_active(STOCK_UNIT) == "active" and self.systemd.simulate_process else []
        return procscan.process_running([STOCK_PROC_PREFIX], self.proc)

    def stock_state(self) -> dict:
        return {"active": self.systemd.is_active(STOCK_UNIT), "enabled": self.systemd.is_enabled(STOCK_UNIT),
                "processes": self.stock_processes(), "version": self.stock_version()}

    def stock_viable(self) -> dict:
        """Read-only preflight: can the stock daemon take the panel back?"""
        reasons = []
        if not self.systemd.exists(STOCK_UNIT):
            reasons.append(f"{STOCK_UNIT} not found")
        daemon = self.paths.stock_daemon
        if not (daemon.exists() and os.access(daemon, os.X_OK)):
            reasons.append(f"{daemon} missing or not executable")
        ldd = {}
        if not self.paths.dev and daemon.exists():
            rt = self.paths.stock_runtime
            for target in (daemon, rt / "refresh/libjsaux-refresh-gate.so", rt / "plugins/platforms/libqoffscreen.so"):
                if not target.exists():
                    ldd[str(target)] = "missing"
                    reasons.append(f"{target.name} missing")
                    continue
                r = self.runner.run(["ldd", "-r", str(target)], timeout=20,
                                    env={**os.environ, "LD_LIBRARY_PATH": str(rt)})
                bad = [l.strip() for l in (r.text + r.err).splitlines() if "not found" in l or "undefined symbol" in l]
                ldd[str(target)] = "clean" if not bad else bad[:5]
                if bad:
                    reasons.append(f"ldd -r {target.name}: {bad[0]}")
        warnings = [] if os.path.exists("/usr/bin/python3") else ["/usr/bin/python3 missing (stock ExecStop)"]
        installer_needs_decky = not self.systemd.exists("plugin_loader.service") if not self.paths.dev else False
        return {"viable": not reasons, "reasons": reasons, "warnings": warnings, "ldd": ldd,
                "stock_version": self.stock_version(),
                "note": "official installer requires Decky; stock fallback pinned at V1.3"
                if installer_needs_decky else None}

    # ---- the device ---------------------------------------------------------------------
    def device(self) -> dict | None:
        if self.port_device:
            return {"device": self.port_device, "usb_id": "virtual", "bus_port": None, "supply": "weak"}
        devs = discovery.list_allowlisted(self.sys_root)
        if not devs:
            return None
        d = devs[0].as_dict()
        d["supply"] = discovery.supply_mode_for(d.get("bus_port"))
        return d

    def holders(self) -> dict:
        dev = self.device()
        if not dev:
            return {"holders": [], "unknown": []}
        return procscan.tty_holders(dev["device"], self.proc)

    def may_open(self) -> tuple[bool, str]:
        o = self.owner()
        if o.get("owner") != "chaotic":
            return False, "owner is stock (run takeover to drive the panel)"
        if not self.marker_valid():
            return False, "owner_chaotic_marker_invalid: run takeover confirm=true"
        if self.systemd.is_active(STOCK_UNIT) in ("active", "activating", "reloading"):
            return False, "stock_holds_port_while_owner_chaotic: jsaux-matrix-hub is active"
        if self.stock_processes():
            return False, "stock_holds_port_while_owner_chaotic: a jsaux-matrix-daemon process is running"
        return True, ""

    def connector(self):
        """Called by the hardware worker; returns (transport, info) or raises with the reason."""
        ok, reason = self.may_open()
        if not ok:
            raise PermissionError(reason)
        dev = self.device()
        if dev is None:
            raise FileNotFoundError("no allowlisted panel found (VID 1a86/4348, PID 7523/5523)")
        path = dev["device"]
        if self.paths.dev and not os.path.realpath(path).startswith("/dev/pts/"):
            raise PermissionError(f"dev instance refuses real tty {path} (only ptys are allowed)")
        h = procscan.tty_holders(path, self.proc)
        self.unknown_holders = h["unknown"]
        if h["holders"]:
            raise PermissionError(f"tty held by {h['holders']}")
        lock = lockfile.SerialLock(path, self.lock_dir if self.lock_dir is not None else
                                   (str(self.paths.runtime_dir) if self.paths.dev else None))
        lock.acquire()   # raises LockHeld for a live foreign lock
        try:
            transport = UsbSerialTransport(port=path)
        except Exception:
            lock.release()
            raise
        self.lock = lock
        info = dict(dev)
        info["on_close"] = self._release_lock
        return transport, info

    def _release_lock(self) -> None:
        if self.lock:
            self.lock.release()
            self.lock = None

    def refresh_lock(self) -> None:
        if self.lock:
            ev = self.lock.refresh()
            if ev:
                self.lock_events.append(f"{time.strftime('%H:%M:%S')} {ev}")
                del self.lock_events[:-20]

    # ---- watcher (every 5 s) ----------------------------------------------------------------
    def check_conflict(self, connected: bool) -> str | None:
        o = self.owner()
        conflict = None
        if o.get("owner") == "chaotic":
            if not self.marker_valid():
                conflict = "owner_chaotic_marker_invalid"
            else:
                enabled = self.systemd.is_enabled(STOCK_UNIT)
                active = self.systemd.is_active(STOCK_UNIT)
                if connected and (enabled == "enabled" or active == "active"):
                    conflict = "stock_reenabled"
                elif not connected and (active == "active" or self.stock_processes()):
                    conflict = "stock_holds_port_while_owner_chaotic"
                else:
                    rec = (o.get("takeover") or {}).get("stock_version")
                    cur = self.stock_version()
                    if rec and cur and rec != cur:
                        conflict = "stock_reenabled"
        self.conflict = conflict
        return conflict

    # ---- take-over / hand-back --------------------------------------------------------------
    def _wait_stock_gone(self, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        dev = self.device()
        while time.monotonic() < deadline:
            inactive = self.systemd.is_active(STOCK_UNIT) not in ("active", "activating", "deactivating")
            gone = not self.stock_processes()
            free = True
            if dev:
                free = not procscan.tty_holders(dev["device"], self.proc)["holders"]
            if inactive and gone and free:
                return True
            self.sleep(0.25)
        return False

    def takeover(self, hw, first_frame=None) -> dict:
        if self.owner().get("owner") == "chaotic" and hw.state.connected and not self.conflict:
            # Re-running setup: keep the recorded stock state (handback needs it) and don't
            # reconnect the panel for nothing (found by the installer test, 2026-11-15).
            return {"owner": "chaotic", "changed": False, "port": hw.state.port,
                    "message": "Chaotic already owns the panel"}
        before = self.stock_state()
        stock_info = {"stock_version": before["version"], "stock_unit_sha256": self.stock_unit_hash(),
                      "stock_was": {"active": before["active"], "enabled": before["enabled"]}}
        self.systemd.disable_now(STOCK_UNIT)
        if not self._wait_stock_gone(10.0):
            raise OpError("stock_still_running", "the stock daemon did not release the panel within 10 s",
                          hint="check `systemctl --user status jsaux-matrix-hub`; nothing of ours was changed "
                               "except that the stock unit is now disabled (run handback to restore it)")
        self._write_owner_chaotic(stock_info)
        if not self.paths.dev:
            self.systemd.enable(OUR_UNIT)
        self.conflict = None
        hw.dim_next_connect = first_frame is not None
        hw.reconnect_now()
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not hw.state.connected:
            self.sleep(0.1)
        if not hw.state.connected:
            result = self.handback(hw, force=False, automatic=True)
            raise OpError("takeover_failed", f"could not open the panel: {hw.state.shadow_reason}",
                          handback=result)
        if first_frame is not None:
            first_frame()
        return {"owner": "chaotic", "stock_before": before, "port": hw.state.port}

    def handback(self, hw, force: bool = False, stop_service: bool = False, automatic: bool = False) -> dict:
        pre = self.stock_viable()
        if not pre["viable"] and not force:
            raise OpError("stock_not_viable", "; ".join(pre["reasons"]),
                          hint="Chaotic Pixel keeps the panel. force=true tries anyway (still verified).",
                          preflight=pre)
        write_json(self.paths.handback_pending, {"at": time.time(), "automatic": automatic})
        hw.disconnect("handing back to stock")
        deadline = time.monotonic() + 3
        while hw.state.connected and time.monotonic() < deadline:
            self.sleep(0.05)
        self._release_lock()
        return self.finish_handback(hw, stop_service=stop_service, start=True)

    def finish_handback(self, hw, stop_service: bool = False, start: bool = True, wait_s: float = 20.0) -> dict:
        if start:
            self.systemd.start(STOCK_UNIT)
        deadline = time.monotonic() + wait_s
        dev = None
        ok = False
        while time.monotonic() < deadline:
            ok, dev = stock_connected(self.stock_port)
            if ok:
                break
            self.sleep(0.5)
        if ok:
            self.systemd.enable(STOCK_UNIT)
            self._write_owner_stock()
            if stop_service and not self.paths.dev:
                self.runner.run(["systemctl", "--user", "disable", OUR_UNIT], timeout=10)
            LOG.info("handed back to stock")
            return {"ok": True, "owner": "stock", "stock_device": dev}
        # roll back: stock never connected -> take the panel again through the normal path
        self.systemd.stop(STOCK_UNIT)
        self._wait_stock_gone(10.0)
        try:
            self.paths.handback_pending.unlink()
        except FileNotFoundError:
            pass
        hw.reconnect_now()
        journal = ""
        if not self.paths.dev:
            r = self.runner.run(["journalctl", "--user", "-u", STOCK_UNIT, "-n", "15", "--no-pager"], timeout=5)
            journal = r.text[-3000:]
        LOG.warning("hand-back failed: stock did not connect; Chaotic Pixel keeps the panel")
        return {"ok": False, "error": "stock_not_connected", "owner": "chaotic",
                "message": "stock did not report connected within 20 s. Chaotic Pixel is driving the panel again.",
                "journal": journal}

    def resume_pending(self, hw) -> dict | None:
        """Crash safety: finish a hand-back that was interrupted."""
        if not self.paths.handback_pending.exists():
            return None
        ok, _ = stock_connected(self.stock_port)
        active = self.systemd.is_active(STOCK_UNIT) == "active"
        return self.finish_handback(hw, start=False, wait_s=0.5 if not (ok and active) else 2.0)
