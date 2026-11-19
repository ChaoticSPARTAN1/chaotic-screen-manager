# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Game FPS in a gamescope session (Steam Gaming Mode) from gamescope's own frame timing.

gamescope's ``gamescope_control`` Wayland global gained, in version 6, a per-application query:
the client sends ``request_app_performance_stats(app_id)`` and gamescope answers with
``app_performance_stats(app_id, frametime_ns_lo, frametime_ns_hi)``, the interval between the last
two frames that application committed.  The query is per client and read-only, so asking takes
nothing away from Steam or anyone else.

Why this source exists: in Gaming Mode most games (DXVK / VKD3D / native Vulkan, with
``ENABLE_GAMESCOPE_WSI=1``) present straight to gamescope over Wayland, so Xwayland never sends X
Present notices and ``xpresent.py`` sees nothing.

Written for Chaotic against the Wayland wire format (the wayland.freedesktop.org protocol
documentation and ``wayland.xml``) and gamescope's ``protocol/gamescope-control.xml`` (gamescope is
BSD-2-Clause; only opcode and version numbers are used, no protocol text is copied).  The
socket-alias check and the per-app query follow the approach of the JSAUX PIXEL V1.3 companion
(``refresh/jsaux_fps_wayland.py`` and ``gamescope_socket()`` in ``refresh/jsaux-game-fps.py``);
no V1.3 code is included.

Safety:
* read-only: the only requests ever sent are ``wl_display.get_registry``, ``wl_display.sync``,
  ``wl_registry.bind`` and ``request_app_performance_stats``; never set_look, screenshots, display
  sleep, refresh-cycle or any other control request;
* never opened: the mangoapp SysV message queue and the gamescope stats FIFO (Steam's performance
  overlay and mangoapp keep their data to themselves);
* at most one query outstanding, about 8 per second, a reply deadline, a deadline for the registry
  after connecting, a bounded number of reads per step, messages capped at the libwayland size, a
  non-blocking socket and backoff on every failure; every failure ends as ``fps() is None`` (the
  caller shows "--");
* the socket is resolved from the game's own environment under our XDG_RUNTIME_DIR and verified
  (a socket, owned by us, inside the runtime dir); a socket file existing on its own never
  triggers a connect.

Update-proof: the wire format is spoken directly with the standard library, and the bind asks for
exactly the version whose opcodes are used here, once gamescope advertises at least that version.
"""
from __future__ import annotations

import errno
import os
import re
import select
import socket
import stat as stat_mod
import struct
import threading
import time

from . import procroot, procscan

# ---- protocol facts (wayland.xml, gamescope-control.xml) --------------------------------------
CONTROL_INTERFACE = b"gamescope_control"
NEED_VERSION = 6                   # request_app_performance_stats first appears in v6
USE_VERSION = 6                    # bind at exactly this version: later event changes never reach us

WL_DISPLAY = 1                     # the one pre-existing object; clients allocate ids upward from 2
WL_DISPLAY_SYNC, WL_DISPLAY_GET_REGISTRY = 0, 1
WL_DISPLAY_EV_ERROR, WL_DISPLAY_EV_DELETE_ID = 0, 1
WL_REGISTRY_BIND = 0
WL_REGISTRY_EV_GLOBAL, WL_REGISTRY_EV_GLOBAL_REMOVE = 0, 1
WL_CALLBACK_EV_DONE = 0

CTL_REQUEST_APP_PERFORMANCE_STATS = 6
CTL_EV_FEATURE_SUPPORT = 0
CTL_EV_ACTIVE_DISPLAY_INFO = 1
CTL_EV_APP_PERFORMANCE_STATS = 3

HEADER = 8
MAX_MESSAGE = 4096                 # libwayland's per-message limit

# ---- our own tuning ---------------------------------------------------------------------------
POLL_INTERVAL_S = 0.125            # next query this long after a reply (about 8 a second)
REPLY_DEADLINE_S = 0.75            # an unanswered query is given up after this long
AFTER_MISS_S = 1.0                 # after a missed reply, ask again at most once a second
MISSES_BEFORE_RECONNECT = 4
FRESH_FOR_S = 1.25                 # fps() is None once the newest frame time is older than this
WINDOW = 6                         # frame times averaged (harmonic: frames / total time)
FRAME_NS_MIN, FRAME_NS_MAX = 200_000, 5_000_000_000   # accepted: 0.2 ms (5000 fps) .. 5 s
READ_CHUNK = 4096
READS_PER_STEP = 16                # a peer that never stops sending cannot pin the thread
CONNECT_TIMEOUT_S = 0.25
SEND_TIMEOUT_S = 0.25
REGISTRY_DEADLINE_S = 2.5          # connected but the registry round-trip never completed
RETRY_GONE_S = (2.0, 8.0)          # refused / missing socket: first retry, then every
RETRY_ERROR_S = 4.0
RETRY_UNSUPPORTED_S = 60.0         # no gamescope_control, too old, or a protocol error from gamescope
RETRY_SILENT_S = 4.0               # registry deadline or too many missed replies

GAMESCOPE_NAME = re.compile(r"^gamescope-\d+$")
STEAM_CLIENT_APP_ID = 769          # the Steam client / Big Picture itself, never a game


class ProtocolError(Exception):
    pass


class _Retry(Exception):
    """Close the connection, show ``status`` and connect again ``after`` seconds from now."""

    def __init__(self, status: str, after: float):
        super().__init__(status)
        self.status, self.after = status, after


# ---- app ids ----------------------------------------------------------------------------------
def wire_app_id(canonical) -> int | None:
    """The 32-bit id gamescope knows a game by.  A Steam AppID fits in 32 bits and is used as is;
    a 64-bit non-Steam shortcut id (``(appid << 32) | 0x02000000``) is reduced to its upper word.
    0, negatives, 769 (the Steam client) and other 64-bit values give None."""
    try:
        value = int(str(canonical).strip())
    except (TypeError, ValueError):
        return None
    if value <= 0 or value == STEAM_CLIENT_APP_ID:
        return None
    if value < (1 << 32):
        return value
    upper, lower = divmod(value, 1 << 32)
    if upper < (1 << 32) and lower == 0x02000000:
        return upper
    return None


# ---- socket resolution ------------------------------------------------------------------------
def _verify(path: str, runtime_real: str, uid: int, stat=os.stat) -> str:
    """'ok', or the reason ``path`` is not a gamescope socket we may use."""
    try:
        st = stat(path)
    except OSError:
        return "missing"
    if not stat_mod.S_ISSOCK(st.st_mode):
        return "not socket"
    if st.st_uid != uid:
        return "wrong owner"
    if os.path.dirname(os.path.realpath(path)) != runtime_real:
        return "outside runtime dir"
    return "ok"


def _host_sockets(runtime_real: str, uid: int, stat) -> dict[tuple[int, int], str]:
    """(st_dev, st_ino) -> path for every verified ``gamescope-<n>`` socket in the runtime dir."""
    found: dict[tuple[int, int], str] = {}
    try:
        names = sorted(os.listdir(runtime_real))
    except OSError:
        return found
    for name in names:
        if not GAMESCOPE_NAME.match(name):
            continue
        path = os.path.join(runtime_real, name)
        if _verify(path, runtime_real, uid, stat) != "ok":
            continue
        try:
            st = stat(path)
        except OSError:
            continue
        found.setdefault((st.st_dev, st.st_ino), path)
    return found


def _through_container(game_pid, value, runtime_real, uid, proc, stat) -> str | None:
    """A container-side absolute socket path, mapped to the host socket with the same inode.

    The container path is walked from ``/proc/<pid>/root`` without following any symlink (an
    absolute link inside the container would resolve on the host) and must end on a socket owned by
    ``uid``; the walk has a deadline, so a hung mount in the container cannot hold the poll."""
    ident = procroot.socket_identity(f"{proc}/{game_pid}/root", value, uid)
    if ident is None:
        return None
    return _host_sockets(runtime_real, uid, stat).get(ident)


def _display_values(game_pid, chain, proc) -> list[tuple[str, int, bool]]:
    """(GAMESCOPE_WAYLAND_DISPLAY, pid, pid is in our mount namespace): host ancestors first."""
    own = procscan.mnt_ns("self", proc)
    out = []
    for pid in chain:
        if procscan.mnt_ns(pid, proc) == own:
            value = procscan.read_environ(pid, proc).get("GAMESCOPE_WAYLAND_DISPLAY")
            if value:
                out.append((value, pid, True))
    if game_pid:
        value = procscan.read_environ(game_pid, proc).get("GAMESCOPE_WAYLAND_DISPLAY")
        if value:
            out.append((value, game_pid, False))
    return out


def resolve_socket(game_pid: int | None, chain: list[int], runtime_dir: str | None, proc: str = "/proc",
                   uid: int | None = None, stat=os.stat) -> tuple[str | None, dict]:
    """The verified gamescope Wayland socket of the game's session, or None, plus how it was found.

    Candidates are ``GAMESCOPE_WAYLAND_DISPLAY`` of host-namespace ancestors (reaper and
    steam-launch-wrapper carry the host environment), then of the game itself.  A bare
    ``gamescope-<n>`` is looked up in our own XDG_RUNTIME_DIR.  An absolute path on the game (a
    container path) counts only when it is the very same socket inode as a verified host socket."""
    info: dict = {"tried": []}
    if not runtime_dir:
        info["check"] = "no XDG_RUNTIME_DIR"
        return None, info
    uid = os.getuid() if uid is None else uid
    runtime_real = os.path.realpath(runtime_dir)
    values = _display_values(game_pid, chain, proc)
    if not values:
        info["check"] = "no GAMESCOPE_WAYLAND_DISPLAY"
        return None, info
    for value, pid, host in values:
        path = None
        if GAMESCOPE_NAME.match(value):
            candidate = os.path.join(runtime_real, value)
            check = _verify(candidate, runtime_real, uid, stat)
            path = candidate if check == "ok" else None
        elif not host and value.startswith("/") and ".." not in value.split("/"):
            path = _through_container(game_pid, value, runtime_real, uid, proc, stat)
            check = "ok" if path else "container path not a host gamescope socket"
        else:
            check = "rejected name"
        info["tried"].append({"name": value, "pid": pid, "check": check})
        info["check"] = check
        if path:
            info.update(name=os.path.basename(path), from_pid=pid)
            return path, info
    return None, info


def resolve_named_socket(name: str, runtime_dir: str | None, info: dict | None = None,
                         uid: int | None = None, stat=os.stat) -> tuple[str | None, dict]:
    """A bare ``gamescope-<n>`` taken from the session's gamescope-environment file, verified like
    any other candidate."""
    info = dict(info or {})
    tried = list(info.get("tried", []))
    if not runtime_dir or not GAMESCOPE_NAME.match(name or ""):
        info["tried"] = tried + [{"name": name, "pid": None, "check": "rejected name"}]
        return None, info
    uid = os.getuid() if uid is None else uid
    runtime_real = os.path.realpath(runtime_dir)
    path = os.path.join(runtime_real, name)
    check = _verify(path, runtime_real, uid, stat)
    info["tried"] = tried + [{"name": name, "pid": None, "check": check, "from": "gamescope-environment"}]
    info["check"] = check
    if check != "ok":
        return None, info
    info.update(name=name, from_pid=None)
    return path, info


# ---- wire format ------------------------------------------------------------------------------
def _uint(value: int) -> bytes:
    return struct.pack("<I", value)


def _string(value: bytes) -> bytes:
    """A Wayland string: uint32 length including the NUL, the bytes, NUL, zero padding to 4."""
    body = value + b"\0"
    return _uint(len(body)) + body + bytes(-len(body) % 4)


def encode(obj: int, opcode: int, *args: bytes) -> bytes:
    """One request: object id, then (total size << 16 | opcode), then the encoded arguments."""
    body = b"".join(args)
    size = HEADER + len(body)
    if size > MAX_MESSAGE:
        raise ValueError("request too large")
    return _uint(obj) + _uint((size << 16) | opcode) + body


def bind_request(registry: int, name: int, version: int, new_id: int) -> bytes:
    """wl_registry.bind(name, new_id) with an untyped new_id: interface string, version, id."""
    return encode(registry, WL_REGISTRY_BIND, _uint(name), _string(CONTROL_INTERFACE), _uint(version),
                  _uint(new_id))


class _Args:
    """Reads the arguments of one event body, refusing to run past its end."""

    def __init__(self, body: bytes):
        self.body, self.pos = body, 0

    def _take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.body):
            raise ProtocolError("argument runs past the message")
        chunk = self.body[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def uint(self) -> int:
        return struct.unpack("<I", self._take(4))[0]

    def string(self) -> bytes:
        n = self.uint()
        raw = self._take(n + (-n % 4))
        return raw[:n].rstrip(b"\0") if n else b""

    def uint_array(self) -> list[int]:
        n = self.uint()
        raw = self._take(n + (-n % 4))[:n - n % 4]
        return list(struct.unpack(f"<{len(raw) // 4}I", raw))


class _Inbox:
    """Bytes from the socket, cut into whole messages.  Only a trailing partial message is kept,
    so the buffer never grows past one message plus one read."""

    def __init__(self):
        self.data = bytearray()

    def __len__(self) -> int:
        return len(self.data)

    def clear(self) -> None:
        self.data.clear()

    def feed(self, chunk: bytes) -> list[tuple[int, int, bytes]]:
        self.data += chunk
        out, pos = [], 0
        while len(self.data) - pos >= HEADER:
            obj, word = struct.unpack_from("<II", self.data, pos)
            size, opcode = word >> 16, word & 0xFFFF
            if size < HEADER or size > MAX_MESSAGE or size % 4:
                raise ProtocolError(f"bad message size {size}")
            if len(self.data) - pos < size:
                break
            out.append((obj, opcode, bytes(self.data[pos + HEADER:pos + size])))
            pos += size
        del self.data[:pos]
        return out


def _connect_unix(path: str, timeout: float) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.setblocking(False)
    except OSError:
        sock.close()
        raise
    return sock


# ---- one connection ---------------------------------------------------------------------------
class FrameSession:
    """One (socket, app id) pairing.  ``step()`` does one bounded unit of work (connect, read,
    answer events, send the next query) and returns how long to wait before the next step.  It
    never raises: every failure becomes a status string and a scheduled reconnect."""

    DOWN, REGISTRY, BOUND = "down", "registry", "bound"

    def __init__(self, path: str, app_id: int, clock=time.monotonic, connect=_connect_unix):
        self.path, self.app_id = path, int(app_id)
        self._clock, self._connect = clock, connect
        self._lock = threading.Lock()
        self._inbox = _Inbox()
        self._recent: list[tuple[float, int]] = []    # (arrival, frametime ns), newest last
        self.sock: socket.socket | None = None
        self.phase = self.DOWN
        self.next_connect = 0.0
        self.gone_count = 0
        self._next_id = 2
        self.registry_id = self.callback_id = self.control_id = 0
        self.control_name = 0
        self.advertised_version = 0
        self.bound_version = 0
        self.registry_deadline = 0.0
        self.asked_at: float | None = None
        self.next_poll = 0.0
        self.misses = 0
        self.socket_check = "not tried"
        self.status = "idle"
        self.last_error: str | None = None
        self.features: dict = {}
        self.display_info: dict | None = None
        self.last_reply_at: float | None = None
        self.last_frametime_ns: int | None = None
        self.counters = {"connects": 0, "reconnects": 0, "requests_sent": 0, "replies_ok": 0,
                         "replies_filtered": 0, "wrong_app_replies": 0, "last_wrong_app": None,
                         "timeouts": 0}

    # ---- reading the result ---------------------------------------------------------------
    def fps(self) -> float | None:
        with self._lock:
            if not self._recent or self._clock() - self._recent[-1][0] > FRESH_FOR_S:
                return None
            total = sum(ns for _, ns in self._recent)
            return len(self._recent) * 1e9 / total

    def stats(self) -> dict:
        now, value = self._clock(), self.fps()
        with self._lock:
            features, display = dict(self.features), self.display_info
        return {"socket": self.path, "app_id": self.app_id, "socket_check": self.socket_check,
                "phase": self.phase, "advertised_version": self.advertised_version or None,
                "bound_version": self.bound_version or None, "features": features, "display_info": display,
                **self.counters,
                "last_reply_age_ms": None if self.last_reply_at is None else int((now - self.last_reply_at) * 1000),
                "last_frametime_ms": None if self.last_frametime_ns is None else round(self.last_frametime_ns / 1e6, 3),
                "fps": None if value is None else round(value, 1), "status": self.status,
                "last_error": self.last_error}

    # ---- driving ----------------------------------------------------------------------------
    def step(self) -> float:
        now = self._clock()
        try:
            if self.sock is None:
                return self._try_connect(now)
            self._read(now)
            return self._schedule(now)
        except _Retry as retry:
            self._disconnect(retry.status, now + retry.after)
            return min(retry.after, 0.5)
        except (OSError, ProtocolError, struct.error, ValueError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._disconnect(f"error: {exc}", now + RETRY_ERROR_S)
            return 0.5

    def wait(self, delay: float, stop: threading.Event) -> None:
        """Sleep up to ``delay``; while connected, at most 0.1 s and woken early by incoming data."""
        if self.sock is not None:
            try:
                select.select([self.sock], [], [], max(0.0, min(delay, 0.1)))
            except (OSError, ValueError):
                pass
            return
        stop.wait(max(0.01, min(delay, 0.5)))

    def close(self) -> None:
        self._disconnect("stopped", self._clock())

    # ---- connection -------------------------------------------------------------------------
    def _new_id(self) -> int:
        oid, self._next_id = self._next_id, self._next_id + 1
        return oid

    def _try_connect(self, now: float) -> float:
        if now < self.next_connect:
            return min(self.next_connect - now, 0.5)
        try:
            self.sock = self._connect(self.path, CONNECT_TIMEOUT_S)
        except OSError as exc:
            self.sock = None
            if exc.errno not in (errno.ECONNREFUSED, errno.ENOENT, errno.ENOTSOCK):
                self.socket_check = "connect failed"
                raise
            refused = exc.errno == errno.ECONNREFUSED
            self.socket_check = "refused" if refused else "missing"
            self.last_error = f"connect: {exc}"
            after = RETRY_GONE_S[min(self.gone_count, 1)]
            self.gone_count += 1
            raise _Retry("nothing listening on the socket" if refused else "socket missing", after) from None
        self.counters["connects"] += 1
        self.counters["reconnects"] = self.counters["connects"] - 1
        self.gone_count = 0
        self.socket_check = "connected"
        self._next_id = 2
        self.registry_id, self.callback_id = self._new_id(), self._new_id()
        self.control_id = self.control_name = self.advertised_version = self.bound_version = 0
        self.misses = 0
        self.asked_at = None
        self.phase = self.REGISTRY
        self.registry_deadline = now + REGISTRY_DEADLINE_S
        self.status = "waiting for the registry"
        self._send(encode(WL_DISPLAY, WL_DISPLAY_GET_REGISTRY, _uint(self.registry_id))
                   + encode(WL_DISPLAY, WL_DISPLAY_SYNC, _uint(self.callback_id)))
        return 0.0

    def _disconnect(self, status: str, next_connect: float) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.phase = self.DOWN
        self.asked_at = None
        self._inbox.clear()
        self.next_connect = next_connect
        self.status = status
        with self._lock:
            self._recent.clear()

    def _send(self, data: bytes) -> None:
        deadline = self._clock() + SEND_TIMEOUT_S
        view = memoryview(data)
        while view:
            try:
                view = view[self.sock.send(view):]
                continue
            except BlockingIOError:
                pass
            left = deadline - self._clock()
            if left <= 0:
                raise OSError("send timed out")
            select.select([], [self.sock], [], min(left, SEND_TIMEOUT_S))
            if self._clock() >= deadline:
                raise OSError("send timed out")

    def _read(self, now: float) -> None:
        for _ in range(READS_PER_STEP):
            try:
                chunk = self.sock.recv(READ_CHUNK)
            except (BlockingIOError, InterruptedError):
                return
            if not chunk:
                raise OSError("gamescope closed the connection")
            for obj, opcode, body in self._inbox.feed(chunk):
                self._on_event(obj, opcode, _Args(body), now)
                if self.sock is None:
                    return

    # ---- events -------------------------------------------------------------------------------
    def _on_event(self, obj: int, opcode: int, args: _Args, now: float) -> None:
        if obj == WL_DISPLAY:
            if opcode == WL_DISPLAY_EV_ERROR:
                failed, code, text = args.uint(), args.uint(), args.string()
                self.last_error = (f"wl_display.error on object {failed}, code {code}: "
                                   f"{text.decode(errors='replace')}")
                raise _Retry(f"gamescope reported a protocol error (object {failed}, code {code})",
                             RETRY_UNSUPPORTED_S)
            return
        if obj == self.registry_id:
            if opcode == WL_REGISTRY_EV_GLOBAL:
                name, interface, version = args.uint(), args.string(), args.uint()
                if interface == CONTROL_INTERFACE and not self.control_name:
                    self.control_name, self.advertised_version = name, version
            elif opcode == WL_REGISTRY_EV_GLOBAL_REMOVE and self.control_name and args.uint() == self.control_name:
                raise _Retry("gamescope_control was withdrawn", RETRY_ERROR_S)
            return
        if obj == self.callback_id and opcode == WL_CALLBACK_EV_DONE and self.phase == self.REGISTRY:
            self._bind(now)
            return
        if obj and obj == self.control_id:
            self._on_control(opcode, args, now)

    def _bind(self, now: float) -> None:
        if not self.control_name:
            raise _Retry("gamescope offers no gamescope_control", RETRY_UNSUPPORTED_S)
        if self.advertised_version < NEED_VERSION:
            raise _Retry(f"gamescope_control is v{self.advertised_version}, v{NEED_VERSION} needed",
                         RETRY_UNSUPPORTED_S)
        self.control_id = self._new_id()
        self.bound_version = USE_VERSION
        self._send(bind_request(self.registry_id, self.control_name, USE_VERSION, self.control_id))
        self.phase = self.BOUND
        self.next_poll = now
        self.status = "bound, no frame time yet"

    def _on_control(self, opcode: int, args: _Args, now: float) -> None:
        if opcode == CTL_EV_APP_PERFORMANCE_STATS:
            app, low, high = args.uint(), args.uint(), args.uint()
            if app != self.app_id:
                self.counters["wrong_app_replies"] += 1
                self.counters["last_wrong_app"] = app
                return
            self.asked_at = None
            self.misses = 0
            self.last_reply_at = now
            self.next_poll = now + POLL_INTERVAL_S
            ns = (high << 32) | low
            self.last_frametime_ns = ns
            if not FRAME_NS_MIN <= ns <= FRAME_NS_MAX:
                self.counters["replies_filtered"] += 1
                return
            self.counters["replies_ok"] += 1
            with self._lock:
                self._recent.append((now, ns))
                del self._recent[:-WINDOW]
            self.status = "sampling"
        elif opcode == CTL_EV_FEATURE_SUPPORT:
            feature, version, flags = args.uint(), args.uint(), args.uint()
            with self._lock:
                self.features[str(feature)] = {"version": version, "flags": flags}
        elif opcode == CTL_EV_ACTIVE_DISPLAY_INFO:
            info = _display_info(args)
            with self._lock:
                self.display_info = info

    # ---- queries ------------------------------------------------------------------------------
    def _schedule(self, now: float) -> float:
        if self.phase == self.REGISTRY:
            left = self.registry_deadline - now
            if left <= 0:
                self.counters["timeouts"] += 1
                raise _Retry("registry never answered, reconnecting", RETRY_SILENT_S)
            return min(0.1, left)
        if self.asked_at is not None:
            left = self.asked_at + REPLY_DEADLINE_S - now
            if left > 0:
                return min(0.1, left)
            self.asked_at = None
            self.misses += 1
            self.counters["timeouts"] += 1
            self.status = f"no frame time for app {self.app_id}"
            self.next_poll = now + AFTER_MISS_S
            if self.misses >= MISSES_BEFORE_RECONNECT:
                raise _Retry(f"no frame time for app {self.app_id} after {self.misses} tries, reconnecting",
                             RETRY_SILENT_S)
        if now < self.next_poll:
            return min(0.1, self.next_poll - now)
        self._send(encode(self.control_id, CTL_REQUEST_APP_PERFORMANCE_STATS, _uint(self.app_id)))
        self.counters["requests_sent"] += 1
        self.asked_at = now
        return 0.1


def _display_info(args: _Args) -> dict | None:
    """active_display_info(connector_name, display_make, display_model: string, display_flags: uint,
    valid_refresh_rates: array of uint), kept for fps_debug only."""
    try:
        name, make, model = args.string(), args.string(), args.string()
        flags = args.uint()
        rates = args.uint_array()
    except (ProtocolError, struct.error):
        return None
    return {"name": name.decode(errors="replace"), "make": make.decode(errors="replace"),
            "model": model.decode(errors="replace"), "flags": flags, "refresh_rates": rates[:64]}


# ---- background thread ------------------------------------------------------------------------
class GamescopeFrameSampler:
    """Runs one FrameSession on a daemon thread named "gamescope-fps".  The FPS provider calls
    ``update`` about once a second; the same (socket, app id) keeps the running thread, anything
    else replaces it.  ``fps()`` is the current value or None."""

    def __init__(self, clock=time.monotonic, connect=_connect_unix):
        self._clock, self._connect = clock, connect
        self._lock = threading.Lock()
        self._halt = threading.Event()
        self.thread: threading.Thread | None = None
        self.session: FrameSession | None = None
        self.key: tuple[str, int] | None = None
        self.starts = 0

    def update(self, socket_path: str | None, app_id: int | None) -> None:
        if not socket_path or not app_id:
            self.stop()
            return
        key = (str(socket_path), int(app_id))
        if key == self.key and self.thread is not None and self.thread.is_alive():
            return
        self.stop()
        session, halt = FrameSession(key[0], key[1], self._clock, self._connect), threading.Event()
        thread = threading.Thread(target=self._loop, args=(session, halt), name="gamescope-fps", daemon=True)
        with self._lock:
            self.key, self.session, self._halt, self.thread = key, session, halt, thread
        self.starts += 1
        thread.start()

    def stop(self) -> None:
        with self._lock:
            self._halt.set()
            self.key = None
            self.session = None

    def fps(self) -> float | None:
        session = self.session
        return session.fps() if session else None

    @property
    def status(self) -> str:
        session = self.session
        return session.status if session else "idle"

    def stats(self) -> dict:
        session = self.session
        return session.stats() if session else {"status": "idle"}

    @staticmethod
    def _loop(session: FrameSession, halt: threading.Event) -> None:
        try:
            while not halt.is_set():
                session.wait(session.step(), halt)
        finally:
            session.close()
