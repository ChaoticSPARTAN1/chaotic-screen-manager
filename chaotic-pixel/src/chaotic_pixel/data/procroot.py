# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Files inside another process's root (``/proc/<pid>/root``), opened without following links.

A game in a container (pressure-vessel) names paths in its own environment.  Reading them as
``/proc/<pid>/root`` + path is not enough: the kernel resolves an absolute symlink found on the way
against *our* root, so a container link ``/run/x -> /home/me/.secret`` would open the host file.
Here the path is walked one component at a time from an ``O_PATH`` descriptor of the process root,
every step with ``O_NOFOLLOW`` (a symlink anywhere ends the walk), and the last component must be a
regular file or a socket owned by our uid.

The walk can block in the kernel (a hung FUSE mount inside the container), so it runs on a worker
thread with a deadline; a worker that is still stuck makes further lookups under the same root fail
at once instead of piling up threads.
"""

from __future__ import annotations

import os
import stat
import threading

DEADLINE_S = 1.0
MAX_STUCK = 4                  # stuck workers in total before every lookup is refused

_stuck: dict[str, threading.Thread] = {}
_stuck_lock = threading.Lock()


class RootedPath(str):
    """A path inside a process root.  It reads as ``<root><inner>`` (for logs and cache keys) and
    carries both parts, so a reader can open it with :func:`read_file` instead of a plain open."""

    root: str
    inner: str

    def __new__(cls, root: str, inner: str) -> "RootedPath":
        obj = super().__new__(cls, root + inner)
        obj.root, obj.inner = root, inner
        return obj


def valid_inner(path) -> bool:
    """An absolute path with no ``..`` component (and no NUL)."""
    return (isinstance(path, str) and path.startswith("/") and "\0" not in path
            and ".." not in path.split("/"))


def _components(inner: str) -> list[str]:
    if not valid_inner(inner):
        raise ValueError(f"not an absolute path without '..': {inner!r}")
    parts = [p for p in inner.split("/") if p and p != "."]
    if not parts:
        raise ValueError("empty path")
    return parts


def _walk(root: str, inner: str, kind: str, uid: int) -> int:
    """O_PATH descriptor of ``inner`` under ``root``; no symlink is followed below ``root``."""
    parts = _components(inner)
    fd = os.open(root, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for name in parts[:-1]:
            nxt = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = nxt
        last = os.open(parts[-1], os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
    finally:
        os.close(fd)
    try:
        st = os.fstat(last)
        want = stat.S_ISREG if kind == "file" else stat.S_ISSOCK
        if not want(st.st_mode):
            raise PermissionError(f"not a {kind}: {inner}")
        if st.st_uid != uid:
            raise PermissionError(f"not owned by uid {uid}: {inner}")
    except BaseException:
        os.close(last)
        raise
    return last


def _with_deadline(root: str, fn, timeout: float):
    """``fn()`` on a worker thread; None when it fails or is not done within ``timeout``."""
    with _stuck_lock:
        for key, thread in list(_stuck.items()):
            if not thread.is_alive():
                del _stuck[key]
        if root in _stuck or len(_stuck) >= MAX_STUCK:
            return None
    box: dict = {}
    done = threading.Event()

    def run() -> None:
        try:
            box["value"] = fn()
        except Exception:  # noqa: BLE001 -- any failure is "not usable"
            box["value"] = None
        finally:
            done.set()

    worker = threading.Thread(target=run, name="chaotic-procroot", daemon=True)
    worker.start()
    if not done.wait(timeout):
        with _stuck_lock:
            _stuck[root] = worker
        return None
    return box.get("value")


def read_file(path: RootedPath, limit: int, uid: int | None = None, timeout: float = DEADLINE_S) -> bytes | None:
    """The contents of a regular file of ours of at most ``limit`` bytes inside ``path.root``, else None."""
    uid = os.getuid() if uid is None else uid

    def work() -> bytes | None:
        opath = _walk(path.root, path.inner, "file", uid)
        try:
            # reopen the very inode the walk ended on (no path lookup happens again)
            fd = os.open(f"/proc/self/fd/{opath}", os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
        finally:
            os.close(opath)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != uid or st.st_size > limit:
                return None
            chunks, left = [], limit + 1
            while left > 0:
                chunk = os.read(fd, left)
                if not chunk:
                    break
                chunks.append(chunk)
                left -= len(chunk)
            data = b"".join(chunks)
            return data if len(data) <= limit else None
        finally:
            os.close(fd)

    return _with_deadline(path.root, work, timeout)


def socket_identity(root: str, inner: str, uid: int | None = None,
                    timeout: float = DEADLINE_S) -> tuple[int, int] | None:
    """(st_dev, st_ino) of a socket of ours at ``inner`` inside ``root``, else None."""
    uid = os.getuid() if uid is None else uid

    def work() -> tuple[int, int]:
        fd = _walk(root, inner, "socket", uid)
        try:
            st = os.fstat(fd)
            return st.st_dev, st.st_ino
        finally:
            os.close(fd)

    return _with_deadline(root, work, timeout)
