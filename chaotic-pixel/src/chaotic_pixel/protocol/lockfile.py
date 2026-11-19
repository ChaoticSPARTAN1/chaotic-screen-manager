# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Best-effort Qt-compatible serial lock file (``LCK..ttyUSB0``).

This is a courtesy to the stock daemon, never a decision input: Qt's
``QLockFile`` deletes any lock whose mtime is older than 30 s, whose PID names
a different executable, or that comes from a previous boot. ``TIOCEXCL`` is the
real exclusion (see serial_posix.py). We keep our lock fresh (``refresh`` every
10 s from the serial worker) and re-create it when it disappears.

Format (five lines, as written by QLockFile): pid, application name, host
name, machine id, boot id. The application name must be
``basename(readlink /proc/self/exe)`` or Qt's process-name check fails.
"""

from __future__ import annotations

import os
import socket
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# Qt's QSerialPort lock directory order (qttylocker / qserialport_unix.cpp).
QT_LOCK_DIRS = (
    "/var/lock", "/etc/locks", "/var/spool/locks", "/var/spool/uucp",
    "/tmp", "/var/tmp", "/var/lock/lockdev", "/run/lock",
)
QT_STALE_LOCK_TIME_S = 30.0
REFRESH_INTERVAL_S = 10.0


class LockHeld(RuntimeError):
    def __init__(self, path: str, info: "LockInfo") -> None:
        super().__init__(f"live foreign lock {path} held by pid {info.pid} ({info.app})")
        self.path = path
        self.info = info


@dataclass(frozen=True)
class LockInfo:
    pid: int
    app: str
    host: str
    machine_id: str
    boot_id: str
    mtime: float


@dataclass
class HostIdentity:
    proc_root: str = "/proc"
    machine_id_path: str = "/etc/machine-id"
    boot_id_path: str = "/proc/sys/kernel/random/boot_id"

    def machine_id(self) -> str:
        return _read(self.machine_id_path)

    def boot_id(self) -> str:
        return _read(self.boot_id_path)

    def exe_basename(self, pid: int) -> str | None:
        try:
            return os.path.basename(os.readlink(f"{self.proc_root}/{pid}/exe"))
        except OSError:
            return None

    def pid_exists(self, pid: int) -> bool:
        return pid > 0 and os.path.exists(f"{self.proc_root}/{pid}")


def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def lock_name(device: str) -> str:
    return "LCK.." + os.path.basename(device)


def lock_dir(dirs=QT_LOCK_DIRS) -> str | None:
    for d in dirs:
        if os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK):
            return d
    return None


def read_lock(path: str) -> LockInfo | None:
    try:
        st = os.stat(path)
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return None
    lines += [""] * (5 - len(lines))
    try:
        pid = int(lines[0].strip())
    except ValueError:
        pid = -1
    return LockInfo(pid, lines[1].strip(), lines[2].strip(), lines[3].strip(), lines[4].strip(), st.st_mtime)


def foreign_lock_is_live(info: LockInfo, ident: HostIdentity) -> bool:
    """Our liveness rule: PID alive, exe basename equals line 2, same boot."""
    if not ident.pid_exists(info.pid):
        return False
    exe = ident.exe_basename(info.pid)  # None when unreadable (foreign uid): fall back to pid + boot id
    if exe is not None and exe != info.app:
        return False
    if info.boot_id and info.boot_id != ident.boot_id():
        return False
    return True


def qt_considers_stale(info: LockInfo, ident: HostIdentity, now: float | None = None) -> bool:
    """Re-implementation of QLockFile's stale rules (used by tests against our own lock)."""
    now = time.time() if now is None else now
    if now - info.mtime > QT_STALE_LOCK_TIME_S:
        return True
    if not ident.pid_exists(info.pid):
        return True
    exe = ident.exe_basename(info.pid)
    if exe is not None and exe != info.app:
        return True
    if info.boot_id and info.boot_id != ident.boot_id():
        return True
    return False


class SerialLock:
    def __init__(self, device: str, directory: str | None = None, ident: HostIdentity | None = None) -> None:
        self.ident = ident or HostIdentity()
        self.directory = directory if directory is not None else lock_dir()
        self.path = os.path.join(self.directory, lock_name(device)) if self.directory else None
        self.held = False
        self.events: list[str] = []

    def _content(self) -> str:
        pid = os.getpid()
        app = self.ident.exe_basename(pid) or os.path.basename(sys.executable)
        return "\n".join([str(pid), app, socket.gethostname(), self.ident.machine_id(), self.ident.boot_id()]) + "\n"

    def _create(self) -> None:
        assert self.path
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            os.write(fd, self._content().encode())
        finally:
            os.close(fd)

    def is_ours(self) -> bool:
        if not self.path:
            return False
        info = read_lock(self.path)
        return info is not None and info.pid == os.getpid()

    def acquire(self) -> None:
        """Create our lock. Raises LockHeld for a live foreign lock; cleans stale ones."""
        if not self.path:
            self.events.append("no writable lock directory")
            return
        for _ in range(3):
            try:
                self._create()
                self.held = True
                return
            except FileExistsError:
                info = read_lock(self.path)
                if info is None:
                    continue
                if info.pid == os.getpid():
                    self.held = True
                    return
                if foreign_lock_is_live(info, self.ident):
                    raise LockHeld(self.path, info)
                try:
                    os.unlink(self.path)
                    self.events.append(f"removed stale lock of pid {info.pid}")
                except OSError as exc:
                    self.events.append(f"stale lock not removable: {exc}")
                    return
        self.events.append("lock creation raced; continuing without lock")

    def refresh(self) -> str | None:
        """Touch our lock; re-create when missing or replaced. Returns an event or None."""
        if not self.held or not self.path:
            return None
        if self.is_ours():
            try:
                os.utime(self.path)
                return None
            except OSError:
                pass
        event = "lock file missing" if not os.path.exists(self.path) else "lock file replaced"
        try:
            if os.path.exists(self.path):
                info = read_lock(self.path)
                if info and foreign_lock_is_live(info, self.ident):
                    self.events.append(event + " by a live foreign holder")
                    return event + " by a live foreign holder"
                os.unlink(self.path)
            self._create()
        except OSError as exc:
            event += f" (re-create failed: {exc})"
        self.events.append(event)
        return event

    def release(self) -> None:
        if self.held and self.path and self.is_ours():
            try:
                os.unlink(self.path)
            except OSError:
                pass
        self.held = False
