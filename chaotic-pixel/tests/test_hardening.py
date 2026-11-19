# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Credentials stay on their URL; container paths are walked without links; Codex lock files are
never locked; the shared theme file is read capped and non-blocking."""

from __future__ import annotations

import fcntl
import http.server
import json
import os
import socket
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from tests import _util  # noqa: F401  (puts src/ on sys.path)
from tests.test_data import FakeProc

from chaotic_pixel.api import client
from chaotic_pixel.data import base, codex_quota as cq, fps, gamescope_frames as gf, procroot, xpresent
from chaotic_pixel.ui import theme

SECRET = "Bearer s3cret-token"


class _Recorder(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        srv = self.server
        srv.seen.append(dict(self.headers))
        if srv.redirect_to:
            self.send_response(302)
            self.send_header("Location", srv.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.do_GET()


def _server(testcase, redirect_to=None):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    srv.seen, srv.redirect_to = [], redirect_to
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    testcase.addCleanup(srv.server_close)
    testcase.addCleanup(srv.shutdown)
    return srv


class CredentialRedirects(unittest.TestCase):
    def _pair(self):
        other = _server(self)                       # "another host": localhost, not 127.0.0.1
        first = _server(self, redirect_to=f"http://localhost:{other.server_port}/stolen")
        return first, other

    def test_bearer_token_never_follows_a_redirect(self):
        first, other = self._pair()
        req = urllib.request.Request(f"http://127.0.0.1:{first.server_port}/usage",
                                     headers={"Authorization": SECRET, "ChatGPT-Account-Id": "acct"})
        with self.assertRaises(client.HttpStatusError) as caught:
            client.open_bytes(req, 5)
        self.assertEqual(caught.exception.code, 302)
        self.assertEqual(len(first.seen), 1)
        self.assertEqual(other.seen, [], "the redirect target must not be contacted at all")

    def test_codex_usage_request_through_http_get_json(self):
        first, other = self._pair()
        login = ("s3cret-token", "acct")
        headers = cq.CodexQuotaProvider()._headers(login)
        with mock.patch.dict(os.environ, {"CHAOTIC_PIXEL_NO_NETWORK": ""}):
            with self.assertRaises(client.HttpStatusError):
                base.http_get_json(f"http://127.0.0.1:{first.server_port}/wham/usage", None, headers, 5)
        self.assertEqual(other.seen, [])

    def test_admin_token_never_follows_a_redirect(self):
        first, other = self._pair()
        reply = client.call(f"http://127.0.0.1:{first.server_port}", "takeover", {}, timeout=5, token="adm1n")
        self.assertFalse(reply.get("ok", True))
        self.assertEqual(other.seen, [])

    def test_plain_requests_still_follow_redirects(self):
        first, other = self._pair()
        self.assertEqual(json.loads(client.open_bytes(f"http://127.0.0.1:{first.server_port}/", 5)), {"ok": True})
        self.assertEqual(len(other.seen), 1)

    def test_credentials_never_go_over_plain_http_off_this_machine(self):
        req = urllib.request.Request("http://example.invalid/usage", headers={"Authorization": SECRET})
        with mock.patch("socket.create_connection", side_effect=AssertionError("no connection may be made")):
            with self.assertRaises(client.CredentialRefused):
                client.open_bytes(req, 5)


class LoopbackNeverProxied(unittest.TestCase):
    """http_proxy/HTTP_PROXY set (no no_proxy): a token bound for this machine goes direct."""

    def setUp(self):
        self.proxy = _server(self)                  # a fake proxy that must never see the token
        self.target = _server(self)
        url = f"http://127.0.0.1:{self.proxy.server_port}"
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "http_proxy", "https_proxy")}
        env.update(http_proxy=url, HTTP_PROXY=url)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _assert_direct(self):
        self.assertEqual(self.proxy.seen, [], "the proxy must not receive the token")
        self.assertEqual(len(self.target.seen), 1)

    def test_the_proxy_is_really_in_use_without_a_credential(self):
        client.open_bytes(f"http://127.0.0.1:{self.target.server_port}/plain", 5)
        self.assertEqual(len(self.proxy.seen), 1)
        self.assertEqual(self.target.seen, [])

    def test_bearer_token_goes_direct(self):
        for host in ("127.0.0.1", "localhost"):
            with self.subTest(host=host):
                self.proxy.seen.clear()
                self.target.seen.clear()
                req = urllib.request.Request(f"http://{host}:{self.target.server_port}/usage",
                                             headers={"Authorization": SECRET})
                self.assertEqual(json.loads(client.open_bytes(req, 5)), {"ok": True})
                self._assert_direct()

    def test_admin_token_goes_direct(self):
        reply = client.call(f"http://127.0.0.1:{self.target.server_port}", "takeover", {}, timeout=5, token="adm1n")
        self.assertEqual(reply, {"ok": True})
        self._assert_direct()
        self.assertEqual(self.target.seen[0].get("X-Chaotic-Token"), "adm1n")


class ContainerRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = _util.mkdtemp(self, short=True)
        self.root = self.tmp / "container"
        (self.root / "run/pv").mkdir(parents=True)
        self.host_secret = self.tmp / "host-secret"
        self.host_secret.write_bytes(b"HOST")

    def test_regular_file_is_read_and_symlinks_are_refused(self):
        (self.root / "run/pv/Xauthority").write_bytes(b"COOKIE")
        os.symlink(self.host_secret, self.root / "run/pv/link")             # absolute link: host file
        os.symlink(self.tmp, self.root / "run/hostdir")                      # link in the middle
        root = str(self.root)
        self.assertEqual(procroot.read_file(procroot.RootedPath(root, "/run/pv/Xauthority"), 64), b"COOKIE")
        self.assertIsNone(procroot.read_file(procroot.RootedPath(root, "/run/pv/link"), 64))
        self.assertIsNone(procroot.read_file(procroot.RootedPath(root, "/run/hostdir/host-secret"), 64))
        self.assertIsNone(procroot.read_file(procroot.RootedPath(root, "/run/../host-secret"), 64))
        os.mkfifo(self.root / "run/pv/fifo")
        self.assertIsNone(procroot.read_file(procroot.RootedPath(root, "/run/pv/fifo"), 64))
        self.assertIsNone(procroot.read_file(procroot.RootedPath(root, "/run/pv/Xauthority"), 64,
                                             uid=os.getuid() + 1), "another user's file")

    def test_game_xauthority_is_read_through_the_root(self):
        proc = FakeProc(self.tmp / "proc")
        proc.add(10, "steam", 1, {"DISPLAY": ":0"})
        proc.add(30, "game.exe", 10, {"SteamAppId": "570", "DISPLAY": ":1", "XAUTHORITY": "/run/pv/link"},
                 mnt="mnt:[9]")
        os.symlink(self.host_secret, self.root / "run/pv/link")
        os.symlink(self.root, self.tmp / "proc/30/root")
        cands = fps.xcred_candidates(30, {}, str(self.tmp / "proc"), str(self.tmp / "run"))
        auth = cands[0]["xauthority"]
        self.assertIsInstance(auth, procroot.RootedPath)
        with mock.patch.object(xpresent, "_read_small_file", side_effect=AssertionError("plain open")):
            self.assertEqual(xpresent.read_cookie(auth, 1), (b"", b""), "a link to a host file is never read")

    def test_steam_ancestor_in_another_mount_namespace(self):
        proc = FakeProc(self.tmp / "proc")
        proc.add(10, "steam", 1, {"DISPLAY": ":0", "XAUTHORITY": "/home/x/.Xauthority"}, mnt="mnt:[9]")
        proc.add(11, "steam", 1, {"DISPLAY": ":0", "XAUTHORITY": "/home/x/.Xauthority"})
        proc.add(12, "steam", 1, {"DISPLAY": ":0", "XAUTHORITY": "../../etc/x"}, mnt="mnt:[9]")
        p = fps.FpsProvider(proc=str(self.tmp / "proc"))
        calls = []
        p.focus_reader = lambda display, auth: calls.append((display, auth)) or {}
        p._focus([10])
        self.assertIsInstance(calls[0][1], procroot.RootedPath)
        self.assertEqual(calls[0][1], f"{self.tmp}/proc/10/root/home/x/.Xauthority")
        p._focus_cache = None
        p._focus([11])
        self.assertNotIsInstance(calls[-1][1], procroot.RootedPath)
        self.assertEqual(calls[-1][1], "/home/x/.Xauthority", "same namespace: taken as is")
        p._focus_cache = None
        calls.clear()
        p._focus([12])
        self.assertEqual(calls, [(":0", None)], "bad path in another namespace: no auth")

    def test_container_socket_link_is_refused(self):
        runtime = self.tmp / "run"
        runtime.mkdir()
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(runtime / "gamescope-0"))
        os.link(runtime / "gamescope-0", self.root / "run/pv/gs")          # bind-mount stand-in: same inode
        os.symlink(runtime / "gamescope-0", self.root / "run/pv/gs-link")
        proc = FakeProc(self.tmp / "proc")
        proc.add(30, "game.exe", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "/run/pv/gs"}, mnt="mnt:[9]")
        os.symlink(self.root, self.tmp / "proc/30/root")
        path, _info = gf.resolve_socket(30, [], str(runtime), str(self.tmp / "proc"))
        self.assertEqual(path, str(runtime / "gamescope-0"))
        proc.add(31, "game.exe", 1, {"GAMESCOPE_WAYLAND_DISPLAY": "/run/pv/gs-link"}, mnt="mnt:[9]")
        os.symlink(self.root, self.tmp / "proc/31/root")
        self.assertIsNone(gf.resolve_socket(31, [], str(runtime), str(self.tmp / "proc"))[0])

    def test_hung_lookup_has_a_deadline(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def hang(*a, **k):
            release.wait(10)
            raise OSError("released")
        root = str(self.root)
        with mock.patch.object(procroot, "_walk", side_effect=hang):
            t0 = time.monotonic()
            self.assertIsNone(procroot.socket_identity(root, "/run/pv/gs", timeout=0.2))
            self.assertLess(time.monotonic() - t0, 2)
            t1 = time.monotonic()
            self.assertIsNone(procroot.socket_identity(root, "/run/pv/gs", timeout=5))
            self.assertLess(time.monotonic() - t1, 0.5, "a root with a stuck lookup is refused at once")
        release.set()
        for _ in range(100):
            with procroot._stuck_lock:
                if not any(t.is_alive() for t in procroot._stuck.values()):
                    break
            time.sleep(0.02)


class CodexWriterLocks(unittest.TestCase):
    TID = "0199aaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    def setUp(self):
        self.home = _util.mkdtemp(self)
        (self.home / "thread-writer-locks").mkdir()
        self.lock = self.home / "thread-writer-locks" / f"{self.TID}.lock"
        self.lock.write_text("")

    def test_detects_a_holder_without_locking(self):
        if cq.held_locks() is None:
            self.skipTest("/proc/locks is not readable here")
        fd = os.open(self.lock, os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with mock.patch("fcntl.flock", side_effect=AssertionError("must not lock")), \
                mock.patch("fcntl.lockf", side_effect=AssertionError("must not lock")):
            self.assertTrue(cq.writer_lock_held(self.lock))
            rec = [r for r in cq.local_threads(self.home, time.time()) if r["id"] == self.TID]
            self.assertEqual([r["busy"] for r in rec], [True])
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertFalse(cq.writer_lock_held(self.lock))

    def test_proc_locks_parsing(self):
        st = os.stat(self.lock)
        line = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
        locks = self.home / "locks"
        locks.write_text(f"1: FLOCK  ADVISORY  WRITE 99 {line} 0 EOF\n")
        self.assertTrue(cq.writer_lock_held(self.lock, proc_locks=str(locks)))
        locks.write_text(f"1: FLOCK  ADVISORY  WRITE 99 00:01:1 0 EOF\n1: -> FLOCK  ADVISORY  WRITE 98 {line} 0 EOF\n")
        self.assertFalse(cq.writer_lock_held(self.lock, proc_locks=str(locks)), "a waiter is not a holder")

    def test_without_proc_locks_the_rollout_mtime_decides(self):
        now = time.time()
        day = time.strftime("%Y/%m/%d", time.localtime(now))
        sessions = self.home / "sessions" / day
        sessions.mkdir(parents=True)
        rollout = sessions / f"rollout-2026-11-19T10-00-00-{self.TID}.jsonl"
        rollout.write_text("{}\n")
        missing = str(self.home / "no-such-locks")
        self.assertIsNone(cq.writer_lock_held(self.lock, proc_locks=missing))
        os.utime(rollout, (now - 5, now - 5))
        rec = [r for r in cq.local_threads(self.home, now, proc_locks=missing) if r["id"] == self.TID]
        self.assertEqual([r["busy"] for r in rec], [True])
        os.utime(rollout, (now - 300, now - 300))
        rec = [r for r in cq.local_threads(self.home, now, proc_locks=missing) if r["id"] == self.TID]
        self.assertEqual([r["busy"] for r in rec], [False])


class SharedThemeFile(unittest.TestCase):
    def setUp(self):
        self.tmp = _util.mkdtemp(self)
        self.path = self.tmp / "theme.json"

    def test_valid_file(self):
        self.path.write_text('{"theme": "light"}')
        self.assertEqual(theme.read_shared(self.path), "light")

    def test_fifo_symlink_and_oversized_read_as_missing(self):
        os.mkfifo(self.path)
        t0 = time.monotonic()
        self.assertIsNone(theme.read_shared(self.path), "a FIFO never blocks the reader")
        self.assertLess(time.monotonic() - t0, 1)
        os.unlink(self.path)
        real = self.tmp / "real.json"
        real.write_text('{"theme": "light"}')
        os.symlink(real, self.path)
        self.assertIsNone(theme.read_shared(self.path))
        os.unlink(self.path)
        self.path.write_text('{"theme": "light", "pad": "' + "x" * 5000 + '"}')
        self.assertIsNone(theme.read_shared(self.path))


if __name__ == "__main__":
    unittest.main()
