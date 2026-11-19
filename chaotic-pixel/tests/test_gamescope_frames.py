# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""gamescope_control frame-time reader against a fake gamescope Wayland server: wire format,
version gating, filtering, timeouts, backoff, socket resolution, and the never-opened guard."""
from __future__ import annotations

import ast
import errno
import os
import socket
import struct
import threading
import time
import unittest
from pathlib import Path

from tests import _util
from tests.test_data import FakeProc
from chaotic_pixel.data import gamescope_frames as gf

APP = 4251460
SHORTCUT_64 = (3000000001 << 32) | 0x02000000


def wl_str(b: bytes) -> bytes:
    raw = b + b"\0"
    return struct.pack("<I", len(raw)) + raw + b"\0" * ((-len(raw)) % 4)


def msg(obj, op, payload=b""):
    return struct.pack("<II", obj, ((8 + len(payload)) << 16) | op) + payload


def parse(buf: bytes):
    out = []
    while len(buf) >= 8:
        obj, word = struct.unpack_from("<II", buf)
        size = word >> 16
        out.append((obj, word & 0xFFFF, buf[8:size], buf[:size]))
        buf = buf[size:]
    return out


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Peer:
    """The server end of a socketpair, driven synchronously by the test."""

    def __init__(self):
        self.client, self.server = socket.socketpair()
        self.client.setblocking(False)
        self.server.settimeout(1.0)
        self.connects = 0

    def connect(self, path, timeout):
        self.connects += 1
        return self.client

    def read(self):
        self.server.setblocking(False)
        data = b""
        try:
            while True:
                chunk = self.server.recv(65536)
                if not chunk:
                    break
                data += chunk
        except BlockingIOError:
            pass
        return parse(data)

    def send(self, data: bytes):
        self.server.sendall(data)

    def registry(self, version=6, offer=True, name=7):
        ev = msg(2, 0, struct.pack("<I", 1) + wl_str(b"wl_compositor") + struct.pack("<I", 5))
        if offer:
            ev += msg(2, 0, struct.pack("<I", name) + wl_str(b"gamescope_control") + struct.pack("<I", version))
        ev += msg(3, 0, struct.pack("<I", 1))
        self.send(ev)

    def perf(self, app, ns):
        self.send(msg(4, 3, struct.pack("<III", app, ns & 0xFFFFFFFF, ns >> 32)))

    def close(self):
        for s in (self.client, self.server):
            try:
                s.close()
            except OSError:
                pass


def session(peer, clock, app=APP):
    return gf.FrameSession("/run/user/1000/gamescope-0", app, clock=clock, connect=peer.connect)


class WireFormat(unittest.TestCase):
    def setUp(self):
        self.peer = Peer()
        self.addCleanup(self.peer.close)
        self.clock = Clock()

    def _bound(self, version=6):
        s = session(self.peer, self.clock)
        s.step()                                     # connect: get_registry + sync
        sent = self.peer.read()
        self.assertEqual([(o, op) for o, op, _, _ in sent], [(1, 1), (1, 0)])
        self.assertEqual(sent[0][2], struct.pack("<I", 2))
        self.assertEqual(sent[1][2], struct.pack("<I", 3))
        self.peer.registry(version)
        s.step()
        return s

    def test_bind_bytes_exact_for_v6_and_v7(self):
        for version in (6, 7):
            peer = Peer()
            self.addCleanup(peer.close)
            s = gf.FrameSession("p", APP, clock=self.clock, connect=peer.connect)
            s.step()
            peer.read()
            peer.registry(version)
            s.step()
            sent = peer.read()
            bind = [raw for o, op, _, raw in sent if (o, op) == (2, 0)]
            name = b"gamescope_control\0" + b"\0" * 2         # 18 bytes padded to 20
            payload = struct.pack("<I", 7) + struct.pack("<I", 18) + name + struct.pack("<II", 6, 4)
            self.assertEqual(bind, [struct.pack("<II", 2, ((8 + len(payload)) << 16) | 0) + payload])
            self.assertEqual((s.advertised_version, s.bound_version), (version, 6))

    def test_request_carries_the_wire_app_id(self):
        s = self._bound()
        s.step()
        reqs = [(o, op, d) for o, op, d, _ in self.peer.read() if o == 4]
        self.assertEqual(reqs[-1], (4, 6, struct.pack("<I", APP)))
        self.assertEqual(gf.wire_app_id(SHORTCUT_64), 3000000001)
        self.assertEqual(gf.wire_app_id(str(APP)), APP)
        self.assertIsNone(gf.wire_app_id((5 << 32) | 1))
        self.assertIsNone(gf.wire_app_id("0"))
        self.assertIsNone(gf.wire_app_id("769"), "the Steam client itself")
        self.assertIsNone(gf.wire_app_id("nope"))

    def test_one_request_in_flight_at_about_10_hz(self):
        s = self._bound()
        s.step()
        self.assertEqual(s.counters["requests_sent"], 1)
        for _ in range(5):                            # no reply yet: nothing more is sent
            self.clock.t += 0.05
            s.step()
        self.assertEqual(s.counters["requests_sent"], 1)
        self.peer.perf(APP, 16_666_667)
        s.step()                                      # reply consumed; next request waits 125 ms
        self.assertEqual(s.counters["requests_sent"], 1)
        self.clock.t += 0.1
        s.step()
        self.assertEqual(s.counters["requests_sent"], 1)
        self.clock.t += 0.03
        s.step()
        self.assertEqual(s.counters["requests_sent"], 2)

    def test_fps_from_frametimes(self):
        s = self._bound()
        for ns, want in ((16_670_000, 60.0), (8_330_000, 120.0)):
            for _ in range(8):
                s.step()
                self.peer.perf(APP, ns)
                s.step()
                self.clock.t += 0.13
            self.assertAlmostEqual(s.fps(), want, delta=0.5)

    def test_wrong_app_and_out_of_range_frametimes_are_dropped(self):
        s = self._bound()
        s.step()
        self.peer.perf(999, 16_666_667)
        for ns in (0, 50_000, 20_000_000_000):
            self.peer.perf(APP, ns)
        s.step()
        self.assertEqual(s.counters["wrong_app_replies"], 1)
        self.assertEqual(s.counters["last_wrong_app"], 999)
        self.assertEqual(s.counters["replies_filtered"], 3)
        self.assertEqual(s.counters["replies_ok"], 0)
        self.assertIsNone(s.fps())

    def test_old_or_missing_interface_is_refused_without_bind(self):
        for kw, status in (({"version": 5}, "gamescope_control is v5, v6 needed"),
                           ({"offer": False}, "gamescope offers no gamescope_control")):
            peer = Peer()
            self.addCleanup(peer.close)
            s = gf.FrameSession("p", APP, clock=self.clock, connect=peer.connect)
            s.step()
            peer.read()
            peer.registry(**kw)
            s.step()
            self.assertEqual(s.status, status)
            self.assertNotIn((2, 0), [(o, op) for o, op, _, _ in peer.read()])
            self.assertIsNone(s.sock)
            self.assertGreaterEqual(s.next_connect - self.clock.t, 29)

    def test_display_error_backs_off(self):
        s = self._bound()
        self.peer.send(msg(1, 0, struct.pack("<II", 4, 2) + wl_str(b"not allowed")))
        s.step()
        self.assertIn("protocol error", s.status)
        self.assertIn("not allowed", s.last_error)
        self.assertIsNone(s.sock)
        self.assertGreater(s.next_connect, self.clock.t)
        self.assertIsNone(s.fps())

    def test_fragmented_frames_still_parse(self):
        s = self._bound()
        s.step()
        data = msg(4, 3, struct.pack("<III", APP, 16_666_667, 0))
        data += msg(4, 0, struct.pack("<III", 1, 1, 0))           # feature_support
        for i in range(len(data)):
            self.peer.send(data[i:i + 1])
            s.step()
        self.assertEqual(s.counters["replies_ok"], 1)
        self.assertEqual(s.features, {"1": {"version": 1, "flags": 0}})
        self.assertAlmostEqual(s.fps(), 60.0, delta=0.1)

    def test_withdrawn_global_reconnects(self):
        s = self._bound()
        self.peer.send(msg(2, 1, struct.pack("<I", 1)))           # some other global goes away
        s.step()
        self.assertIsNotNone(s.sock)
        self.peer.send(msg(2, 1, struct.pack("<I", 7)))           # ours goes away
        s.step()
        self.assertIsNone(s.sock)
        self.assertIn("withdrawn", s.status)

    def test_mixed_frametimes_average_as_frames_over_time(self):
        s = self._bound()
        for ns in (10_000_000, 30_000_000):                       # 100 fps and 33.3 fps
            s.step()
            self.peer.perf(APP, ns)
            s.step()
            self.clock.t += 0.13
        self.assertAlmostEqual(s.fps(), 50.0, delta=0.01)          # 2 frames in 40 ms

    def test_display_info_is_parsed_for_debug(self):
        s = self._bound()
        info = wl_str(b"eDP-1") + wl_str(b"Valve") + wl_str(b"ANX7530") + struct.pack("<I", 1)
        info += struct.pack("<I", 8) + struct.pack("<II", 60, 90)
        self.peer.send(msg(4, 1, info))
        s.step()
        self.assertEqual(s.display_info["name"], "eDP-1")
        self.assertEqual(s.display_info["refresh_rates"], [60, 90])

    def test_oversize_frame_closes_cleanly(self):
        s = self._bound()
        # the 16-bit size field cannot exceed 65535 on the wire; a size below the 8-byte header is invalid
        self.peer.send(struct.pack("<II", 4, (4 << 16) | 3) + b"\0" * 64)
        s.step()
        self.assertIsNone(s.sock)
        self.assertIn("bad message size", s.status)
        self.assertIsNone(s.fps())

    def test_endless_sender_is_bounded_per_step(self):
        class Flood:
            """Never runs dry: well-formed events for an object we never created."""

            def __init__(self, unit):
                self.n, self.unit, self.pos = 0, unit, 0

            def recv(self, n):
                self.n += 1
                out = bytearray()
                while len(out) < n:                              # a continuous stream of ``unit``
                    take = self.unit[self.pos:self.pos + n - len(out)]
                    out += take
                    self.pos = (self.pos + len(take)) % len(self.unit)
                return bytes(out)

            def close(self):
                pass
        unknown = msg(99, 0, b"\0" * 4)                          # 12 bytes: messages split across reads
        s = gf.FrameSession("p", APP, clock=self.clock, connect=lambda p, t: None)
        s.sock = flood = Flood(unknown)
        s.phase = s.BOUND
        s.next_poll = self.clock.t + 10
        s.step()
        self.assertEqual(flood.n, gf.READS_PER_STEP)
        self.assertIs(s.sock, flood)
        self.assertLess(len(s._inbox), gf.MAX_MESSAGE)
        s.sock = Flood(b"\0" * 8)                                # size 0 header: closed, not buffered
        s.step()
        self.assertIsNone(s.sock)
        self.assertIn("bad message size 0", s.status)
        self.assertEqual(len(s._inbox), 0)

    def test_message_over_libwayland_limit_is_refused(self):
        s = self._bound()
        self.peer.send(struct.pack("<II", 4, ((gf.MAX_MESSAGE + 4) << 16) | 3))
        s.step()
        self.assertIsNone(s.sock)
        self.assertIn("bad message size", s.status)

    def test_registry_that_never_answers_reconnects(self):
        s = session(self.peer, self.clock)
        s.step()                                     # connect: get_registry + sync, then silence
        self.peer.read()
        for _ in range(24):                          # 2.4 s: still waiting for the registry
            self.clock.t += 0.1
            s.step()
        self.assertIsNotNone(s.sock)
        self.assertEqual(s.status, "waiting for the registry")
        self.clock.t += 0.2
        s.step()
        self.assertIsNone(s.sock)
        self.assertIn("registry never answered", s.status)
        self.assertEqual(s.counters["timeouts"], 1)
        self.assertEqual(s.next_connect, self.clock.t + gf.RETRY_SILENT_S)

    def test_silence_times_out_rerequests_at_1_hz_then_reconnects(self):
        s = self._bound()
        self.peer.perf(APP, 16_666_667)
        s.step()
        s.step()
        self.peer.perf(APP, 16_666_667)
        s.step()
        self.assertIsNotNone(s.fps())
        sent_before = s.counters["requests_sent"]
        t0 = self.clock.t
        expired_at = None
        while s.sock is not None and self.clock.t - t0 < 30:
            self.clock.t += 0.05
            s.step()
            if expired_at is None and s.fps() is None:
                expired_at = self.clock.t
        self.assertLessEqual(expired_at - t0, gf.FRESH_FOR_S + 0.06)
        self.assertEqual(s.counters["timeouts"], gf.MISSES_BEFORE_RECONNECT)
        span = self.clock.t - t0
        self.assertLessEqual(s.counters["requests_sent"] - sent_before, span / 1.0 + 1)
        self.assertIn("reconnecting", s.status)
        self.assertGreater(s.next_connect, self.clock.t)


class StaleSocket(unittest.TestCase):
    def test_refused_and_missing_back_off(self):
        tmp = _util.mkdtemp(self, short=True)
        stale = tmp / "gamescope-0"
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(stale))
        srv.close()                                   # bound file, no listener: ECONNREFUSED
        clock = Clock()
        calls = []

        def connect(path, timeout):
            calls.append(clock.t)
            return gf._connect_unix(path, timeout)
        s = gf.FrameSession(str(stale), APP, clock=clock, connect=connect)
        s.step()
        self.assertEqual(s.status, "nothing listening on the socket")
        self.assertEqual(s.socket_check, "refused")
        self.assertIsNone(s.fps())
        for _ in range(15):                           # 1.5 s: still inside the 2 s backoff
            clock.t += 0.1
            s.step()
        self.assertEqual(len(calls), 1)
        clock.t += 0.6
        s.step()
        self.assertEqual(len(calls), 2)
        clock.t += 5
        s.step()
        self.assertEqual(len(calls), 2, "second backoff is 8 s")
        clock.t += 3.1
        s.step()
        self.assertEqual(len(calls), 3)
        os.unlink(stale)
        clock.t += 9
        s.step()
        self.assertEqual(s.socket_check, "missing")
        self.assertIsNone(s.fps())


class FakeGamescope(threading.Thread):
    """A listening gamescope socket in a temp dir answering every request at ``frametime_ns``."""

    def __init__(self, path, version=7, frametime_ns=16_666_667):
        super().__init__(daemon=True)
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(path)
        self.srv.listen(4)
        self.srv.settimeout(5)
        self.version, self.ns = version, frametime_ns
        self.apps = []
        self.done = threading.Event()

    def run(self):
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        conn.settimeout(0.2)
        buf = b""
        reg = msg(2, 0, struct.pack("<I", 9) + wl_str(b"gamescope_control") + struct.pack("<I", self.version))
        conn.sendall(reg + msg(3, 0, struct.pack("<I", 1)))
        while not self.done.is_set():
            try:
                chunk = conn.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while len(buf) >= 8:
                obj, word = struct.unpack_from("<II", buf)
                size = word >> 16
                if len(buf) < size:
                    break
                body, buf = buf[8:size], buf[size:]
                if (obj, word & 0xFFFF) == (4, 6):
                    (app,) = struct.unpack("<I", body)
                    self.apps.append(app)
                    time.sleep(0.005)
                    conn.sendall(msg(4, 3, struct.pack("<III", app, self.ns & 0xFFFFFFFF, self.ns >> 32)))
        conn.close()

    def stop(self):
        self.done.set()
        self.srv.close()


class SamplerThread(unittest.TestCase):
    def _run(self, version, ns, want):
        tmp = _util.mkdtemp(self, short=True)
        path = str(tmp / "gamescope-0")
        fake = FakeGamescope(path, version, ns)
        fake.start()
        self.addCleanup(fake.stop)
        s = gf.GamescopeFrameSampler()
        s.update(path, APP)
        self.addCleanup(s.stop)
        deadline, fps = time.time() + 5, None
        while time.time() < deadline:
            fps = s.fps()
            if fps is not None and s.stats()["replies_ok"] >= 8:
                break
            time.sleep(0.05)
        self.assertAlmostEqual(fps or 0, want, delta=0.5, msg=s.stats())
        self.assertTrue(all(a == APP for a in fake.apps))
        st = s.stats()
        self.assertEqual((st["advertised_version"], st["bound_version"], st["socket_check"]), (version, 6, "connected"))
        self.assertEqual(s.thread.name, "gamescope-fps")
        s.stop()
        self.assertIsNone(s.fps())

    def test_60_fps_v7(self):
        self._run(7, 16_670_000, 60.0)

    def test_120_fps_v6(self):
        self._run(6, 8_330_000, 120.0)

    def test_same_key_does_not_restart(self):
        tmp = _util.mkdtemp(self, short=True)
        s = gf.GamescopeFrameSampler()
        self.addCleanup(s.stop)
        path = str(tmp / "gamescope-0")
        s.update(path, APP)
        t = s.thread
        s.update(path, APP)
        s.update(path, APP)
        self.assertIs(s.thread, t)
        self.assertEqual(s.starts, 1)
        s.update(path, APP + 1)
        self.assertEqual(s.starts, 2)
        s.update(None, APP)
        self.assertIsNone(s.key)
        self.assertEqual(s.status, "idle")


class ResolveSocket(unittest.TestCase):
    def setUp(self):
        self.tmp = _util.mkdtemp(self, short=True)
        self.runtime = self.tmp / "run"
        self.runtime.mkdir()
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(self.runtime / "gamescope-0"))
        self.addCleanup(self.sock.close)
        self.proc = FakeProc(self.tmp / "proc")

    def resolve(self, pid, chain, **kw):
        return gf.resolve_socket(pid, chain, str(self.runtime), str(self.tmp / "proc"), **kw)

    def test_host_ancestor_name_first(self):
        self.proc.add(10, "reaper", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"})
        self.proc.add(30, "game.exe", 10, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-9"}, mnt="mnt:[9]")
        path, info = self.resolve(30, [10])
        self.assertEqual(path, str(self.runtime / "gamescope-0"))
        self.assertEqual(info["from_pid"], 10)

    def test_bad_names_are_rejected(self):
        for bad in ("../x", "/abs", "gamescope-0/../../etc", "wayland-0", "gamescope-"):
            proc = FakeProc(self.tmp / f"p{abs(hash(bad))}")
            proc.add(30, "game.exe", 1, {"GAMESCOPE_WAYLAND_DISPLAY": bad})
            path, info = gf.resolve_socket(30, [], str(self.runtime), str(proc.root))
            self.assertIsNone(path, bad)

    def test_other_uid_and_non_socket_rejected(self):
        self.proc.add(30, "game.exe", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"})
        real = os.stat

        def other_uid(p, *a, **k):
            st = real(p, *a, **k)
            if str(p).endswith("gamescope-0"):
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, os.getuid() + 1,
                                       st.st_gid, st.st_size, 0, 0, 0))
            return st
        path, info = self.resolve(30, [], stat=other_uid)
        self.assertIsNone(path)
        self.assertEqual(info["check"], "wrong owner")
        (self.runtime / "gamescope-1").write_text("")
        proc = FakeProc(self.tmp / "p2")
        proc.add(30, "game.exe", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-1"})
        path, info = gf.resolve_socket(30, [], str(self.runtime), str(proc.root))
        self.assertIsNone(path)
        self.assertEqual(info["check"], "not socket")
        path, info = gf.resolve_socket(30, [], None, str(proc.root))
        self.assertIsNone(path)

    def test_container_alias_only_by_same_inode(self):
        container = self.tmp / "container"
        (container / "run/host").mkdir(parents=True)
        os.link(self.runtime / "gamescope-0", container / "run/host/gs")   # same inode, as a bind mount
        other = socket.socket(socket.AF_UNIX)
        other.bind(str(container / "run/host/other"))
        self.addCleanup(other.close)
        self.proc.add(30, "game.exe", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "/run/host/gs"}, mnt="mnt:[9]")
        os.symlink(container, self.tmp / "proc/30/root")
        path, info = self.resolve(30, [])
        self.assertEqual(path, str(self.runtime / "gamescope-0"))
        proc = FakeProc(self.tmp / "p3")
        proc.add(30, "game.exe", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "/run/host/other"}, mnt="mnt:[9]")
        os.symlink(container, proc.root / "30/root")
        path, info = gf.resolve_socket(30, [], str(self.runtime), str(proc.root))
        self.assertIsNone(path)
        proc.add(31, "game.exe", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "/run/../run/host/gs"}, mnt="mnt:[9]")
        os.symlink(container, proc.root / "31/root")
        self.assertIsNone(gf.resolve_socket(31, [], str(self.runtime), str(proc.root))[0])


class NeverOpened(unittest.TestCase):
    """The mangoapp SysV queue and the gamescope stats FIFO belong to Steam's overlay: never read."""

    FORBIDDEN = ("msgrcv", "msgget", "msgctl", "sysv", "stats.pipe", "gamescope_stats", "gamescope-stats",
                 "ctypes", "ipc")

    def test_no_queue_or_fifo_access_in_code(self):
        src = Path(gf.__file__).parent
        for name in ("gamescope_frames.py", "fps.py", "xpresent.py"):
            tree = ast.parse((src / name).read_text())
            docs = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and node.body:
                    first = node.body[0]
                    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                        docs.add(id(first.value))
            words = []
            for node in ast.walk(tree):
                if id(node) in docs:
                    continue
                if isinstance(node, ast.Name):
                    words.append(node.id)
                elif isinstance(node, ast.Attribute):
                    words.append(node.attr)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    words.extend(a.name for a in node.names)
                    words.append(getattr(node, "module", "") or "")
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if node.value not in ("mangoapp SysV queue", "gamescope stats FIFO"):
                        words.extend(node.value.split())
            # docstrings may say what is never opened; code and other strings may not touch it
            doc_free = [w for w in words if w]
            for w in doc_free:
                lw = w.lower()
                for bad in self.FORBIDDEN:
                    if bad == "ipc":
                        self.assertNotIn(lw, ("ipc", "sysv_ipc"), f"{name}: {w}")
                    else:
                        self.assertNotIn(bad, lw, f"{name}: {w}")

    def test_docstring_still_says_so(self):
        self.assertIn("never opened", gf.__doc__.lower())
        from chaotic_pixel.data import fps
        self.assertIn("Never opened", fps.__doc__)


if __name__ == "__main__":
    unittest.main()
