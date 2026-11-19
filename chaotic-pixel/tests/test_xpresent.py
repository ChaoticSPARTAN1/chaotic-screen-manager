# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""X Present FPS reader against a fake X server (socketpair): wire format, window discovery, FPS."""
from __future__ import annotations

import socket
import struct
import tempfile
import threading
import time
import unittest

from tests import _util
from chaotic_pixel.data import xpresent

PRESENT, GE, XRES = 140, 128, 148
ROOT, TOP, CHILD, OTHER = 0x1E3, 0x400001, 0x400002, 0x500001
FRAME = 0x600001                      # a non-game parent (as in a reparenting / gamescope tree)
ATOMS = {"_NET_CLIENT_LIST": 301, "_NET_WM_PID": 302}


class FakeX(threading.Thread):
    """Answers the few requests the reader makes; then shows frames on CHILD at ``rate`` fps."""

    def __init__(self, sock, *, game_pid=4242, rate=60.0, frames=90, cookie=b"", require_cookie=None,
                 xres=True, label=True, no_client_list=False, xres_extra=False, skip_mode=False):
        super().__init__(daemon=True)
        self.xres, self.label = xres, label
        self.no_client_list, self.xres_extra, self.skip_mode = no_client_list, xres_extra, skip_mode
        self.s, self.pid, self.rate, self.frames = sock, game_pid, rate, frames
        self.require_cookie = require_cookie
        self.selected = []
        self.seq = 0

    def recv(self, n):
        out = b""
        while len(out) < n:
            chunk = self.s.recv(n - len(out))
            if not chunk:
                raise EOFError
            out += chunk
        return out

    def reply(self, body=b"", data_byte=0, extra=b""):
        payload = body.ljust(24, b"\0") + extra
        pad = (4 - len(payload) % 4) % 4
        payload += b"\0" * pad
        self.s.sendall(struct.pack("<BBHI", 1, data_byte, self.seq, (len(payload) - 24) // 4) + payload)

    def run(self):
        try:
            head = self.recv(12)
            nlen, dlen = struct.unpack_from("<HH", head, 6)
            name = self.recv(nlen + (4 - nlen % 4) % 4)[:nlen]
            data = self.recv(dlen + (4 - dlen % 4) % 4)[:dlen]
            if self.require_cookie is not None and data != self.require_cookie:
                reason = b"No protocol specified"
                body = reason + b"\0" * ((4 - len(reason) % 4) % 4)
                self.s.sendall(struct.pack("<BBHHH", 0, len(reason), 11, 0, len(body) // 4) + body)
                return
            vendor = b"Fake"
            fixed = struct.pack("<IIIIHHBBBBBBBBxxxx", 1, 0x00600000, 0x001FFFFF, 0, len(vendor), 65535, 1, 0,
                                0, 0, 32, 32, 8, 255)
            screen = struct.pack("<I", ROOT) + b"\0" * 36
            body = fixed + vendor + screen
            self.s.sendall(struct.pack("<BBHHH", 1, 0, 11, 0, len(body) // 4) + body)
            while True:
                hdr = self.recv(4)
                op, minor, length = struct.unpack("<BBH", hdr)
                req = self.recv(length * 4 - 4)
                self.seq += 1
                if op == 98:
                    (n,) = struct.unpack_from("<H", req, 0)
                    ext = req[4:4 + n].decode()
                    major = {"Present": PRESENT, "Generic Event Extension": GE,
                             "X-Resource": XRES if self.xres else 0}.get(ext, 0)
                    self.reply(struct.pack("<BBBB", 1 if major else 0, major, 0, 0))
                elif op == 16:
                    (n,) = struct.unpack_from("<H", req, 0)
                    name = req[4:4 + n].decode()
                    atom = 0 if (self.no_client_list and name == "_NET_CLIENT_LIST") else ATOMS.get(name, 0)
                    self.reply(struct.pack("<I", atom))
                elif op == 20:
                    win, atom = struct.unpack_from("<II", req, 0)
                    vals = []
                    if win == ROOT and atom == ATOMS["_NET_CLIENT_LIST"]:
                        vals = [OTHER, TOP]
                    elif atom == ATOMS["_NET_WM_PID"] and self.label:
                        vals = [self.pid if win == TOP else 999]
                    self.reply(struct.pack("<III", 6, 0, len(vals)), data_byte=32,
                               extra=struct.pack(f"<{len(vals)}I", *vals))
                elif op == 15:
                    (win,) = struct.unpack_from("<I", req, 0)
                    if self.no_client_list:
                        kids = {ROOT: [OTHER, FRAME], FRAME: [TOP], TOP: [CHILD]}.get(win, [])
                    else:
                        kids = [CHILD] if win == TOP else []
                    self.reply(struct.pack("<IIH", ROOT, 0, len(kids)), extra=struct.pack(f"<{len(kids)}I", *kids))
                elif op == XRES and minor == 0:
                    self.reply(struct.pack("<HH", 1, 2))
                elif op == XRES and minor == 4:
                    _n, win, _mask = struct.unpack_from("<III", req, 0)
                    pid = self.pid if win == TOP else 999
                    pid_entry = struct.pack("<IIII", win, 2, 4, pid)          # value length in bytes
                    if self.xres_extra:   # a ClientXID-style entry with an 8-byte value first
                        self.reply(struct.pack("<I", 2), extra=struct.pack("<IIIII", win, 1, 8, 7, 7) + pid_entry)
                    else:
                        self.reply(struct.pack("<I", 1), extra=pid_entry)
                elif op == GE:
                    self.reply(struct.pack("<HH", 1, 0))
                elif op == PRESENT and minor == 0:
                    self.reply(struct.pack("<II", 1, 2))
                elif op == PRESENT and minor == 3:
                    eid, win, mask = struct.unpack_from("<III", req, 0)
                    self.selected.append(win)
                    if win == CHILD:
                        threading.Thread(target=self.frames_on, args=(win,), daemon=True).start()
        except (EOFError, OSError):
            pass

    def frames_on(self, win):
        ust = 1_000_000
        for _ in range(self.frames):
            mode = 2 if self.skip_mode else 0
            ev = struct.pack("<BBHIHBBIIIQQ", 35, PRESENT, self.seq, 2, 1, 0, mode, 7, win, 1, ust, 0)
            try:
                self.s.sendall(ev)
            except OSError:
                return
            ust += int(1_000_000 / self.rate)
            time.sleep(0.004)


_SOCKETS = []


def pair(**kw):
    a, b = socket.socketpair()
    _SOCKETS.extend((a, b))
    fake = FakeX(b, **kw)
    fake.start()
    return a, fake


def tearDownModule():
    for s in _SOCKETS:
        s.close()


class WireFormat(unittest.TestCase):
    def test_setup_and_requests(self):
        a, fake = pair()
        conn = xpresent.XConnection(a)
        self.assertEqual(conn.root, ROOT)
        self.assertEqual(conn.query_extension("Present"), (PRESENT, 0))
        self.assertIsNone(conn.query_extension("NOPE"))
        self.assertEqual(conn.intern_atom("_NET_WM_PID"), 302)
        self.assertEqual(conn.get_property_u32(ROOT, 301), [OTHER, TOP])
        self.assertEqual(conn.query_tree(TOP), [CHILD])
        conn.close()

    def test_open_refuses_a_display_without_our_socket(self):
        self.assertFalse(xpresent.same_user_socket(":987"))
        self.assertFalse(xpresent.same_user_socket("remote:0"))
        with self.assertRaises(xpresent.XError):
            xpresent.XConnection.open(":987", None)

    def test_refused_connection_is_an_error(self):
        a, fake = pair(require_cookie=b"secret")
        with self.assertRaises(xpresent.XError):
            xpresent.XConnection(a, (b"MIT-MAGIC-COOKIE-1", b"wrong"))

    def test_oversized_reply_is_an_error(self):
        a, fake = pair()
        conn = xpresent.XConnection(a)
        conn.buffer = struct.pack("<BBHI", 1, 0, 1, (xpresent.MAX_PACKET // 4) + 1) + b"\0" * 24
        with self.assertRaises(xpresent.XError):
            conn._packet()
        with self.assertRaises(xpresent.XError):
            conn._read(xpresent.MAX_PACKET + 1)
        conn.close()

    def test_parse_complete_only_counts_shown_pixmaps(self):
        ev = struct.pack("<BBHIHBBIIIQQ", 35, PRESENT, 1, 2, 1, 0, 0, 7, CHILD, 1, 123, 0)
        self.assertEqual(xpresent.parse_complete(ev, PRESENT), (CHILD, 123))
        msc = struct.pack("<BBHIHBBIIIQQ", 35, PRESENT, 1, 2, 1, 1, 0, 7, CHILD, 1, 123, 0)
        self.assertIsNone(xpresent.parse_complete(msc, PRESENT))
        self.assertIsNone(xpresent.parse_complete(ev, PRESENT + 1))
        skip = struct.pack("<BBHIHBBIIIQQ", 35, PRESENT, 1, 2, 1, 0, 2, 7, CHILD, 1, 123, 0)
        self.assertIsNone(xpresent.parse_complete(skip, PRESENT), "a skipped frame was never shown")
        flip = struct.pack("<BBHIHBBIIIQQ", 35, PRESENT, 1, 2, 1, 0, 1, 7, CHILD, 1, 456, 0)
        self.assertEqual(xpresent.parse_complete(flip, PRESENT), (CHILD, 456))

    def test_xres_value_length_is_bytes(self):
        a, fake = pair(xres_extra=True)
        conn = xpresent.XConnection(a)
        self.assertEqual(conn.window_pid(XRES, TOP), 4242)
        conn.close()

    def test_fps_from_times(self):
        self.assertAlmostEqual(xpresent.fps_from_times([0, 16667, 33334, 50001]), 60.0, delta=0.1)
        self.assertIsNone(xpresent.fps_from_times([0, 1]))

    def test_xauthority_cookie(self):
        def entry(num, cookie):
            f = lambda b: struct.pack(">H", len(b)) + b   # noqa: E731
            return struct.pack(">H", 256) + f(b"host") + f(num) + f(b"MIT-MAGIC-COOKIE-1") + f(cookie)
        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(entry(b"1", b"one") + entry(b"0", b"zero"))
        self.assertEqual(xpresent.read_cookie(tf.name, 0), (b"MIT-MAGIC-COOKIE-1", b"zero"))
        import os
        os.unlink(tf.name)
        self.assertEqual(xpresent.read_cookie(None, 0), (b"", b""))
        self.assertEqual(xpresent.parse_display(":1.0"), 1)
        self.assertIsNone(xpresent.parse_display("host:0"))

    def test_xauthority_fifo_device_and_oversize_are_refused(self):
        import os
        import threading
        tmp = _util.mkdtemp(self, short=True)
        fifo = tmp / "fifo"
        os.mkfifo(fifo)
        result = []
        t = threading.Thread(target=lambda: result.append(xpresent.read_cookie(str(fifo), 0)), daemon=True)
        t.start()
        t.join(2)
        self.assertFalse(t.is_alive(), "a FIFO with no writer must not block")
        self.assertEqual(result, [(b"", b"")])
        self.assertEqual(xpresent.read_cookie("/dev/zero", 0), (b"", b""))
        big = tmp / "big"
        big.write_bytes(b"\0" * (xpresent.MAX_XAUTHORITY + 1))
        self.assertEqual(xpresent.read_cookie(str(big), 0), (b"", b""))
        self.assertEqual(xpresent.read_cookie(str(tmp / "absent"), 0), (b"", b""))


class Sampler(unittest.TestCase):
    def test_measures_the_game_window_only(self):
        a, fake = pair(rate=60.0, frames=120)
        s = xpresent.PresentSampler(connect=lambda d, x: xpresent.XConnection(a))
        s.update({4242}, [{"display": ":0", "xauthority": None}])
        deadline = time.time() + 5
        fps = None
        while time.time() < deadline:
            fps = s.fps()
            if fps:
                break
            time.sleep(0.05)
        self.assertIsNotNone(fps, s.status)
        self.assertAlmostEqual(fps, 60.0, delta=1.0)
        self.assertIn(TOP, fake.selected)
        self.assertIn(CHILD, fake.selected)
        self.assertNotIn(OTHER, fake.selected, "never listens to windows of other programs")
        s.stop()
        self.assertIsNone(s.fps())

    def test_unlabelled_window_found_through_x_resource(self):
        """Many games (vkcube, some native ports) never set _NET_WM_PID; the server still knows."""
        a, fake = pair(rate=144.0, frames=200, label=False)
        s = xpresent.PresentSampler(connect=lambda d, x: xpresent.XConnection(a))
        s.update({4242}, [{"display": ":0", "xauthority": None}])
        deadline, fps = time.time() + 5, None
        while time.time() < deadline and not fps:
            fps = s.fps()
            time.sleep(0.05)
        self.assertAlmostEqual(fps or 0, 144.0, delta=2.0, msg=s.status)
        self.assertNotIn(OTHER, fake.selected)
        s.stop()

    def test_label_fallback_without_x_resource(self):
        a, fake = pair(xres=False)
        s = xpresent.PresentSampler(connect=lambda d, x: xpresent.XConnection(a))
        s.update({4242}, [{"display": ":0", "xauthority": None}])
        deadline, fps = time.time() + 5, None
        while time.time() < deadline and not fps:
            fps = s.fps()
            time.sleep(0.05)
        self.assertAlmostEqual(fps or 0, 60.0, delta=1.0, msg=s.status)
        s.stop()

    def test_no_game_window_gives_none(self):
        a, fake = pair(game_pid=1)
        s = xpresent.PresentSampler(connect=lambda d, x: xpresent.XConnection(a))
        s.update({4242}, [{"display": ":0", "xauthority": None}])
        time.sleep(0.5)
        self.assertIsNone(s.fps())
        self.assertTrue(s.status.startswith("no game window found"), s.status)
        s.stop()

    def _wait_fps(self, s, seconds=5):
        deadline, fps = time.time() + seconds, None
        while time.time() < deadline and not fps:
            fps = s.fps()
            time.sleep(0.05)
        return fps

    def test_tree_walk_without_client_list(self):
        """gamescope's Xwayland has no window manager: no _NET_CLIENT_LIST, the tree is walked."""
        a, fake = pair(no_client_list=True)
        s = xpresent.PresentSampler(connect=lambda d, x: xpresent.XConnection(a))
        s.update({4242}, [{"display": ":1", "xauthority": None}], app_id="570")
        fps = self._wait_fps(s)
        self.assertAlmostEqual(fps or 0, 60.0, delta=1.0, msg=s.status)
        self.assertTrue(s.tree_walk_used)
        self.assertIn(TOP, fake.selected)
        self.assertNotIn(OTHER, fake.selected)
        self.assertNotIn(FRAME, fake.selected)
        s.stop()

    def test_falls_through_to_the_display_with_the_game(self):
        empty, _f1 = pair(game_pid=1)
        good, fake = pair()
        socks = {":0": empty, ":1": good}
        s = xpresent.PresentSampler(connect=lambda d, x: xpresent.XConnection(socks[d]), scan_gap_s=0.1)
        s.update({4242}, [{"display": ":0", "xauthority": None, "source": "steam"},
                          {"display": ":1", "xauthority": None, "source": "game"}], app_id="570")
        fps = self._wait_fps(s)
        self.assertAlmostEqual(fps or 0, 60.0, delta=1.0, msg=s.status)
        self.assertEqual(s.attempts[0]["display"], ":0")
        self.assertEqual(s.attempts[0]["result"], "connected / 0 windows")
        self.assertIn(CHILD, fake.selected)
        s.stop()

    def test_skip_mode_frames_are_not_counted(self):
        a, fake = pair(skip_mode=True)
        s = xpresent.PresentSampler(connect=lambda d, x: xpresent.XConnection(a))
        s.update({4242}, [{"display": ":0", "xauthority": None}])
        time.sleep(0.8)
        self.assertIsNone(s.fps())
        s.stop()

    def test_pid_churn_does_not_restart_the_thread(self):
        a, fake = pair()
        s = xpresent.PresentSampler(connect=lambda d, x: xpresent.XConnection(a))
        creds = [{"display": ":0", "xauthority": None}]
        s.update({4242}, creds, app_id="570")
        thread = s.thread
        s.update({4242, 5000}, creds, app_id="570")
        s.update({4242, 5001}, creds, app_id="570")
        self.assertIs(s.thread, thread)
        self.assertEqual(s.starts, 1)
        self.assertEqual(s.pids(), frozenset({4242, 5001}))
        s.stop()


if __name__ == "__main__":
    unittest.main()
