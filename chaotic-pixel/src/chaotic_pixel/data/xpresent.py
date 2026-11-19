# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Game FPS from X Present "frame shown" notices: no Decky, no MangoHud, no extra libraries.

How it works: games (native X11, and Proton/Wine games under XWayland) show each frame with the X
Present extension.  Any X client may ask to be told when a window's frame was shown
(``PresentSelectInput`` with ``CompleteNotify``).  We connect to the X server as a plain observer,
find the game's windows (``_NET_CLIENT_LIST``, or under gamescope a walk of the window tree; owner
by X-Resource, else ``_NET_WM_PID``; then their child windows), listen, and count frames per second
from the server's own timestamps.  Each credential (display + Xauthority) is tried in turn: one that
connects but shows no game window after two scans gives way to the next.

Under gamescope most Vulkan/DXVK/VKD3D games present to gamescope over Wayland and Xwayland sends
no Present notices; ``gamescope_frames.py`` covers those.  OpenGL and non-WSI games still present
through Xwayland and are measured here.

Safety:
* read-only: nothing is drawn, moved, focused or injected; the game, Steam, MangoHud and Steam's
  performance overlay are untouched (the mangoapp queue and gamescope FIFOs are never opened);
* the connection is closed as soon as no game runs; the server then drops our selections;
* if anything is unexpected (no X server, no permission, a native-Wayland game, a session where
  frames bypass X) the result is simply ``None`` and the caller shows "--".

Update-proof: the X11 wire protocol is spoken directly with the standard library (socket/struct),
so no C library or Python package can change underneath it on a SteamOS update.
"""
from __future__ import annotations

import os
import select
import socket
import stat
import struct
import threading
import time
from collections import deque

from . import procroot

PRESENT_COMPLETE_MASK = 2          # PresentCompleteNotifyMask
PRESENT_COMPLETE_NOTIFY = 1        # evtype
KIND_PIXMAP = 0                    # PresentCompleteKindPixmap
MODE_SKIP = 2                      # PresentCompleteModeSkip
GENERIC_EVENT = 35
WINDOW_S = 1.5                     # FPS is measured over this many seconds of frames
MAX_WINDOWS = 48                   # never watch more than this many windows
TREE_DEPTH = 4                     # window-tree walk when there is no _NET_CLIENT_LIST (gamescope)
TREE_MAX_VISIT = 2048
EMPTY_SCANS = 2                    # scans (about 1 s apart) without a game window before the next display
CYCLE_REST_S = 5.0                 # rest after every display was tried
MAX_PACKET = 1 << 20               # largest reply or event we accept (GetProperty/QueryTree need far less)
READ_DEADLINE_S = 5.0              # one packet must arrive within this long, however slowly it drips


class XError(RuntimeError):
    pass


def _pad(n: int) -> int:
    return (4 - n % 4) % 4


def parse_display(display: str) -> int | None:
    """':0' / ':1.0' -> 0 / 1 (local displays only)."""
    if not display or not display.startswith(":"):
        return None
    try:
        return int(display[1:].split(".", 1)[0])
    except ValueError:
        return None


MAX_XAUTHORITY = 64 * 1024     # real Xauthority files are a few hundred bytes


def _read_small_file(path: str, limit: int) -> bytes | None:
    """The contents of a regular file of at most ``limit`` bytes, else None.  The path can come from
    a game's own environment, so a FIFO (opened non-blocking, never read), a device such as
    /dev/zero or an oversized file is refused instead of blocking or reading without end."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
    except (OSError, ValueError):
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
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
    except OSError:
        return None
    finally:
        os.close(fd)


def read_cookie(xauthority: str | None, number: int) -> tuple[bytes, bytes]:
    """MIT-MAGIC-COOKIE-1 for display ``number`` from an Xauthority file, or empty auth."""
    if not xauthority:
        return b"", b""
    if isinstance(xauthority, procroot.RootedPath):     # a game's path inside its container root
        data = procroot.read_file(xauthority, MAX_XAUTHORITY)
    else:
        data = _read_small_file(xauthority, MAX_XAUTHORITY)
    if data is None:
        return b"", b""
    pos, fallback = 0, (b"", b"")

    def field():
        nonlocal pos
        (n,) = struct.unpack_from(">H", data, pos)
        value = data[pos + 2:pos + 2 + n]
        pos += 2 + n
        return value
    try:
        while pos + 2 <= len(data):
            pos += 2                                   # family
            _addr, num, name, cookie = field(), field(), field(), field()
            if name != b"MIT-MAGIC-COOKIE-1":
                continue
            if num == str(number).encode():
                return name, cookie
            if not num and not fallback[0]:
                fallback = (name, cookie)
    except struct.error:
        pass
    return fallback


class XConnection:
    """The handful of X11 requests we need, spoken directly (little-endian)."""

    def __init__(self, sock: socket.socket, auth: tuple[bytes, bytes] = (b"", b"")):
        self.sock = sock
        self.seq = 0
        self.buffer = b""
        self.events: deque = deque()
        name, data = auth
        setup = struct.pack("<BxHHHHxx", 0x6C, 11, 0, len(name), len(data))
        setup += name + b"\0" * _pad(len(name)) + data + b"\0" * _pad(len(data))
        self.sock.sendall(setup)
        head = self._read(8)
        status, _, major, minor, extra = struct.unpack("<BBHHH", head)
        body = self._read(extra * 4)
        if status != 1:
            reason = body[:head[1]].decode(errors="replace") if status == 0 else "authentication required"
            raise XError(f"X server refused the connection: {reason}")
        _rel, self.id_base, self.id_mask, _mb, vlen, _maxreq, nscreens, nformats = struct.unpack_from(
            "<IIIIHHBB", body, 0)
        off = 32 + vlen + _pad(vlen) + 8 * nformats
        (self.root,) = struct.unpack_from("<I", body, off)
        self._next_id = 0

    @classmethod
    def open(cls, display: str, xauthority: str | None, timeout: float = 3.0) -> "XConnection":
        number = parse_display(display)
        if number is None:
            raise XError(f"not a local display: {display!r}")
        if not same_user_socket(display):   # the cookie only ever goes to our own (or root's) X server
            raise XError(f"X socket for {display!r} is missing or not owned by us or root")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(f"/tmp/.X11-unix/X{number}")
        return cls(sock, read_cookie(xauthority, number))

    # -- plumbing -----------------------------------------------------------------------------
    def _read(self, n: int) -> bytes:
        if n > MAX_PACKET:
            raise XError(f"X server announced a {n}-byte packet (limit {MAX_PACKET})")
        deadline = time.monotonic() + READ_DEADLINE_S
        while len(self.buffer) < n:
            if time.monotonic() > deadline:
                raise XError("X server too slow")
            chunk = self.sock.recv(65536)
            if not chunk:
                raise XError("X connection closed")
            self.buffer += chunk
        out, self.buffer = self.buffer[:n], self.buffer[n:]
        return out

    def _packet(self) -> bytes:
        head = self._read(32)
        if head[0] in (1, GENERIC_EVENT) or (head[0] & 0x7F) == GENERIC_EVENT:
            (extra,) = struct.unpack_from("<I", head, 4)
            if extra * 4 > MAX_PACKET:
                raise XError(f"X reply or event of {extra * 4} bytes is over the {MAX_PACKET}-byte limit")
            return head + self._read(extra * 4)
        return head

    def new_id(self) -> int:
        self._next_id += 1
        return self.id_base | (self._next_id & self.id_mask)

    def request(self, opcode: int, data_byte: int, body: bytes, reply: bool = True) -> bytes | None:
        size = 4 + len(body)
        assert size % 4 == 0
        self.sock.sendall(struct.pack("<BBH", opcode, data_byte, size // 4) + body)
        self.seq = (self.seq + 1) & 0xFFFF
        if not reply:
            return None
        while True:
            pkt = self._packet()
            if pkt[0] == 0:
                (seq,) = struct.unpack_from("<H", pkt, 2)
                if seq == self.seq:
                    raise XError(f"X error {pkt[1]} for request {opcode}")
                continue
            if pkt[0] == 1:
                (seq,) = struct.unpack_from("<H", pkt, 2)
                if seq == self.seq:
                    return pkt
                continue
            self.events.append((time.monotonic(), pkt))

    @staticmethod
    def _str(s: str) -> bytes:
        b = s.encode()
        return b + b"\0" * _pad(len(b))

    # -- requests -------------------------------------------------------------------------------
    def query_extension(self, name: str) -> tuple[int, int] | None:
        rep = self.request(98, 0, struct.pack("<Hxx", len(name)) + self._str(name))
        present, major, first_event = rep[8], rep[9], rep[10]
        return (major, first_event) if present else None

    def intern_atom(self, name: str, only_if_exists: bool = True) -> int:
        rep = self.request(16, 1 if only_if_exists else 0, struct.pack("<Hxx", len(name)) + self._str(name))
        return struct.unpack_from("<I", rep, 8)[0]

    def get_property_u32(self, window: int, atom: int, max_items: int = 1024) -> list[int]:
        if not atom:
            return []
        rep = self.request(20, 0, struct.pack("<IIIII", window, atom, 0, 0, max_items))
        fmt = rep[1]
        (n,) = struct.unpack_from("<I", rep, 16)
        if fmt != 32 or n == 0:
            return []
        return list(struct.unpack_from(f"<{n}I", rep, 32))

    def query_tree(self, window: int) -> list[int]:
        rep = self.request(15, 0, struct.pack("<I", window))
        (n,) = struct.unpack_from("<H", rep, 16)
        return list(struct.unpack_from(f"<{n}I", rep, 32)) if n else []

    def xres_version(self, major_opcode: int) -> None:
        self.request(major_opcode, 0, struct.pack("<BBxx", 1, 2))            # XResQueryVersion 1.2

    def window_pid(self, xres_major: int, window: int) -> int | None:
        """The PID of the program that owns ``window``, as the X server knows it (X-Resource
        QueryClientIds, LocalClientPID).  Works even when the program never labels its window."""
        rep = self.request(xres_major, 4, struct.pack("<III", 1, window, 2))
        (n,) = struct.unpack_from("<I", rep, 8)
        off = 32
        for _ in range(n):
            _client, mask, length = struct.unpack_from("<III", rep, off)   # length is in bytes
            off += 12
            if mask & 2 and length >= 4:
                return struct.unpack_from("<I", rep, off)[0]
            off += length + _pad(length)
        return None

    def enable_generic_events(self) -> None:
        ge = self.query_extension("Generic Event Extension")
        if ge:
            self.request(ge[0], 0, struct.pack("<HH", 1, 0))     # GEQueryVersion 1.0: lets us receive Present events

    def present_query_version(self, major_opcode: int) -> None:
        self.request(major_opcode, 0, struct.pack("<II", 1, 2))

    def present_select_input(self, major_opcode: int, eid: int, window: int, mask: int) -> None:
        self.request(major_opcode, 3, struct.pack("<III", eid, window, mask), reply=False)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def parse_complete(pkt: bytes, present_major: int) -> tuple[int, int] | None:
    """(window, ust microseconds) for a PresentCompleteNotify of a shown pixmap, else None."""
    if len(pkt) < 40 or (pkt[0] & 0x7F) != GENERIC_EVENT or pkt[1] != present_major:
        return None
    (evtype,) = struct.unpack_from("<H", pkt, 8)
    if evtype != PRESENT_COMPLETE_NOTIFY or pkt[10] != KIND_PIXMAP or pkt[11] == MODE_SKIP:
        return None                     # a skipped frame was never shown: its UST is not a frame
    window, = struct.unpack_from("<I", pkt, 16)
    ust, = struct.unpack_from("<Q", pkt, 24)
    return window, ust


def fps_from_times(ust_list: list[int]) -> float | None:
    """Frames per second from server timestamps (microseconds)."""
    if len(ust_list) < 3:
        return None
    span = ust_list[-1] - ust_list[0]
    if span <= 0:
        return None
    return (len(ust_list) - 1) * 1_000_000 / span


class _RunState:
    """Per-thread frame record, swapped under the sampler lock so a dying thread never writes into
    its successor's data."""

    def __init__(self):
        self.times: dict[int, deque] = {}
        self.last_event = 0.0
        self.arrivals: deque = deque(maxlen=4096)


class PresentSampler:
    """Background observer of one game's windows.  ``update`` is called about once a second by
    the FPS provider; ``fps()`` returns the current value or None.

    The thread is keyed on the app id plus the credential list (not the PID set): helper processes
    coming and going only refresh the PID set (``set_pids``) and never restart the thread."""

    def __init__(self, connect=XConnection.open, rest_s: float = CYCLE_REST_S, scan_gap_s: float = 1.0):
        self.connect = connect
        self.rest_s, self.scan_gap_s = rest_s, scan_gap_s
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.key = None
        self._pids: frozenset = frozenset()
        self._state = _RunState()
        self.status = "idle"
        self.watching: list[int] = []
        self.attempts: list[dict] = []
        self.tree_walk_used = False
        self.starts = 0

    @property
    def times(self) -> dict:
        return self._state.times

    def set_pids(self, pids) -> None:
        with self.lock:
            self._pids = frozenset(pids)

    def pids(self) -> frozenset:
        with self.lock:
            return self._pids

    def update(self, pids: set[int], creds: list[dict], app_id=None) -> None:
        if not pids:
            self.stop()
            return
        ident = app_id if app_id is not None else frozenset(pids)
        key = (ident, tuple((c.get("display"), c.get("xauthority")) for c in creds))
        self.set_pids(pids)
        if key == self.key and self.thread and self.thread.is_alive():
            return
        self.stop()
        state, stop = _RunState(), threading.Event()
        with self.lock:
            self.key, self._state, self.stop_event = key, state, stop
            self.attempts = []
        self.starts += 1
        self.thread = threading.Thread(target=self._run, args=(list(creds), stop, state),
                                       name="x-present-fps", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        with self.lock:
            self.stop_event.set()
            self.key = None
            self._state = _RunState()
            self.watching = []
        self.status = "idle"

    def fps(self) -> float | None:
        with self.lock:
            st = self._state
            now_us = None
            best = None
            for times in st.times.values():
                if times:
                    now_us = times[-1] if now_us is None else max(now_us, times[-1])
            for times in st.times.values():
                recent = [t for t in times if now_us - t <= WINDOW_S * 1_000_000]
                f = fps_from_times(recent)
                if f is not None and (best is None or f > best):
                    best = f
            stale = st.last_event and time.monotonic() - st.last_event > 2.0
        return None if (best is None or stale) else best

    def events_last(self, seconds: float = 2.0) -> int:
        with self.lock:
            cutoff = time.monotonic() - seconds
            return sum(1 for t in self._state.arrivals if t >= cutoff)

    # -- worker --------------------------------------------------------------------------------
    def _mine(self, stop: threading.Event) -> bool:
        return stop is self.stop_event and not stop.is_set()

    def _set(self, stop: threading.Event, **kw) -> None:
        if not self._mine(stop):
            return
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def _run(self, creds: list[dict], stop: threading.Event, state: _RunState) -> None:
        while not stop.is_set():
            attempts: list[dict] = []
            for c in creds:
                if stop.is_set():
                    return
                result = self._watch(c, stop, state)
                attempts.append({"display": c.get("display"), "auth_source": c.get("source", ""),
                                 "xauthority": bool(c.get("xauthority")), "result": result})
                self._set(stop, attempts=list(attempts))
            if not creds:
                self._set(stop, status="no X display to try")
                return
            self._set(stop, status=f"no game window found ({len(creds)} display(s) tried)", watching=[])
            stop.wait(self.rest_s)

    def _record(self, stop: threading.Event, state: _RunState, pkt: bytes, present_major: int) -> None:
        hit = parse_complete(pkt, present_major)
        if not hit:
            return
        with self.lock:
            state.times.setdefault(hit[0], deque(maxlen=600)).append(hit[1])
            now = time.monotonic()
            state.last_event = now
            state.arrivals.append(now)

    def _watch(self, c: dict, stop: threading.Event, state: _RunState) -> str:
        """Observe one display.  Returns (to try the next one) when it has no game window after
        ``EMPTY_SCANS`` scans, or on an error; otherwise keeps watching until stopped."""
        display = c.get("display") or ""
        try:
            conn = self.connect(display, c.get("xauthority"))
        except (OSError, XError) as error:
            self._set(stop, status=f"connect {display}: {error}")
            return f"connect failed: {error}"
        try:
            present = conn.query_extension("Present")
            if not present:
                self._set(stop, status=f"{display}: X server has no Present extension")
                return "connected / no Present"
            conn.enable_generic_events()
            conn.present_query_version(present[0])
            atoms = {n: conn.intern_atom(n) for n in ("_NET_CLIENT_LIST", "_NET_WM_PID")}
            xres = conn.query_extension("X-Resource")
            if xres:
                conn.xres_version(xres[0])
            atoms["xres"] = xres[0] if xres else 0
            watched: set[int] = set()
            empty_scans = 0
            next_scan = 0.0
            while not stop.is_set():
                now = time.monotonic()
                if now >= next_scan:
                    info: dict = {}
                    for win in self._game_windows(conn, atoms, set(self.pids()), info):
                        if win not in watched and len(watched) < MAX_WINDOWS:
                            conn.present_select_input(present[0], conn.new_id(), win, PRESENT_COMPLETE_MASK)
                            watched.add(win)
                    if watched:
                        self._set(stop, watching=sorted(watched), tree_walk_used=bool(info.get("tree_walk")),
                                  status=f"watching {len(watched)} window(s) on {display}")
                        next_scan = now + 5.0
                    else:
                        empty_scans += 1
                        self._set(stop, status="no game window found", tree_walk_used=bool(info.get("tree_walk")))
                        if empty_scans >= EMPTY_SCANS:
                            return "connected / 0 windows"
                        next_scan = now + self.scan_gap_s
                ready, _, _ = select.select([conn.sock], [], [], 0.5)
                if ready or conn.buffer:
                    try:
                        pkt = conn._packet()
                    except socket.timeout:      # partial packet: the rest arrives on the next pass
                        continue
                    self._record(stop, state, pkt, present[0])
                while conn.events:
                    _t, pkt = conn.events.popleft()
                    self._record(stop, state, pkt, present[0])
            return f"watching {len(watched)}"
        except (OSError, XError, struct.error) as error:
            self._set(stop, status=f"stopped: {error}")
            return f"stopped: {error}"
        finally:
            conn.close()

    @staticmethod
    def _owner(conn: XConnection, atoms: dict, win: int) -> int | None:
        owner = None
        if atoms.get("xres"):
            try:
                owner = conn.window_pid(atoms["xres"], win)
            except XError:
                owner = None
        if owner is None:
            label = conn.get_property_u32(win, atoms["_NET_WM_PID"], 1)
            owner = label[0] if label else None
        return owner

    @classmethod
    def _game_windows(cls, conn: XConnection, atoms: dict, pids: set[int], info: dict | None = None) -> list[int]:
        """Top-level windows owned by a game process (the X server's own record via X-Resource,
        else the window's _NET_WM_PID label), plus their children.  Without a _NET_CLIENT_LIST
        (gamescope's Xwayland has no window manager setting it) the window tree is walked from the
        root instead, to depth 4 and at most 2048 windows."""
        info = {} if info is None else info
        out: list[int] = []

        def add_subtree(win: int) -> None:
            out.append(win)
            stack = [(win, 0)]
            while stack and len(out) < MAX_WINDOWS:
                w, depth = stack.pop()
                if depth >= 3:
                    continue
                for child in conn.query_tree(w):
                    out.append(child)
                    stack.append((child, depth + 1))

        tops = conn.get_property_u32(conn.root, atoms["_NET_CLIENT_LIST"]) if atoms.get("_NET_CLIENT_LIST") else []
        if tops:
            for win in tops:
                if cls._owner(conn, atoms, win) in pids:
                    add_subtree(win)
            return out
        info["tree_walk"] = True
        visited = 0
        stack = [(child, 1) for child in conn.query_tree(conn.root)]
        while stack and visited < TREE_MAX_VISIT and len(out) < MAX_WINDOWS:
            win, depth = stack.pop()
            visited += 1
            if cls._owner(conn, atoms, win) in pids:
                add_subtree(win)
                continue
            if depth < TREE_DEPTH:
                stack.extend((child, depth + 1) for child in conn.query_tree(win))
        info["visited"] = visited
        return out


def same_user_socket(display: str) -> bool:
    """True when /tmp/.X11-unix/X<n> is a socket (not a symlink) owned by us or root.  /tmp/.X11-unix
    is world-writable, so a socket left by another account at a dead display number never gets
    our cookie."""
    n = parse_display(display)
    try:
        st = os.lstat(f"/tmp/.X11-unix/X{n}") if n is not None else None
    except OSError:
        return False
    return st is not None and stat.S_ISSOCK(st.st_mode) and st.st_uid in (os.getuid(), 0)
