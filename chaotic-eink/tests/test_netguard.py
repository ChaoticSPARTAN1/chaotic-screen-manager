# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The Codex login upstream sends with urlopen never follows a redirect to another host."""
from __future__ import annotations

import http.server
import os
import ssl
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from chaotic_eink import netguard, wheel_fetch


class _Recorder(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.server.seen.append(dict(self.headers))
        if self.server.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


def _server(testcase, redirect_to=None):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    srv.seen, srv.redirect_to = [], redirect_to
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    testcase.addCleanup(srv.server_close)
    testcase.addCleanup(srv.shutdown)
    return srv


class CredentialGuard(unittest.TestCase):
    def setUp(self):
        self.other = _server(self)                      # "another host": localhost, not 127.0.0.1
        self.first = _server(self, redirect_to=f"http://localhost:{self.other.server_port}/stolen")
        self.addCleanup(netguard.uninstall)

    def _codex_request(self):
        # the shape upstream's agent_codex sends
        return urllib.request.Request(f"http://127.0.0.1:{self.first.server_port}/backend-api/wham/usage",
                                      headers={"Authorization": "Bearer s3cret", "chatgpt-account-id": "acct",
                                               "User-Agent": "codex_cli_rs", "Accept": "application/json"})

    def test_installed_opener_stops_at_the_redirect(self):
        netguard.install()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self._codex_request(), timeout=5)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 302)
        self.assertEqual(len(self.first.seen), 1)
        self.assertEqual(self.other.seen, [], "the redirect target must not receive the token")

    def test_requests_without_credentials_still_redirect(self):
        with netguard.opener().open(f"http://127.0.0.1:{self.first.server_port}/", timeout=5) as reply:
            self.assertEqual(reply.read(), b"{}")
        self.assertEqual(len(self.other.seen), 1)

    def test_no_credentials_over_plain_http_off_this_machine(self):
        req = urllib.request.Request("http://example.invalid/x", headers={"Authorization": "Bearer s3cret"})
        with mock.patch("socket.create_connection", side_effect=AssertionError("no connection may be made")):
            with self.assertRaises(urllib.error.URLError):
                netguard.opener().open(req, timeout=5)

    def test_pypi_fetch_never_redirects_to_plain_http(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            wheel_fetch._default_opener(f"http://127.0.0.1:{self.first.server_port}/simple", 5)
        caught.exception.close()
        self.assertEqual(self.other.seen, [])

    def _assert_stopped(self, call):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            call()
        caught.exception.close()
        self.assertEqual(caught.exception.code, 302)
        self.assertEqual(len(self.first.seen), 1)
        self.assertEqual(self.other.seen, [], "the redirect target must not receive the token")

    def test_urlopen_with_a_context_stops_at_the_redirect(self):
        # urlopen(context=...) builds its own opener and never uses the installed one
        netguard.install()
        ctx = ssl.create_default_context()
        self._assert_stopped(lambda: urllib.request.urlopen(self._codex_request(), timeout=5, context=ctx))

    def test_urlopen_bound_before_install_with_a_context(self):
        early = netguard._ORIGINAL_URLOPEN            # what ``from urllib.request import urlopen`` holds
        netguard.install()
        ctx = ssl.create_default_context()
        self._assert_stopped(lambda: early(self._codex_request(), timeout=5, context=ctx))

    def test_a_later_install_opener_does_not_drop_the_guard(self):
        netguard.install()
        urllib.request.install_opener(urllib.request.build_opener())
        self._assert_stopped(lambda: urllib.request.urlopen(self._codex_request(), timeout=5))

    def test_a_hand_built_opener_is_guarded_too(self):
        netguard.install()
        self._assert_stopped(lambda: urllib.request.build_opener().open(self._codex_request(), timeout=5))

    def test_install_twice_is_harmless(self):
        netguard.install()
        netguard.install()
        self._assert_stopped(lambda: urllib.request.urlopen(self._codex_request(), timeout=5))
        netguard.uninstall()
        self.assertIs(urllib.request.urlopen, netguard._ORIGINAL_URLOPEN)
        self.assertIs(urllib.request.OpenerDirector.open, netguard._ORIGINAL_OPEN)


class LoopbackNeverProxied(unittest.TestCase):
    def setUp(self):
        self.proxy = _server(self)                      # a fake proxy that must never see the token
        self.target = _server(self)
        url = f"http://127.0.0.1:{self.proxy.server_port}"
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "http_proxy", "https_proxy")}
        env.update(http_proxy=url, HTTP_PROXY=url)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(netguard.uninstall)

    def _request(self, host="127.0.0.1"):
        return urllib.request.Request(f"http://{host}:{self.target.server_port}/v1",
                                      headers={"Authorization": "Bearer s3cret"})

    def _assert_direct(self, open_):
        with open_() as reply:
            self.assertEqual(reply.read(), b"{}")
        self.assertEqual(self.proxy.seen, [], "the proxy must not receive the token")
        self.assertEqual(len(self.target.seen), 1)

    def test_the_proxy_is_really_in_use_without_a_credential(self):
        with netguard.opener().open(f"http://127.0.0.1:{self.target.server_port}/plain", timeout=5) as reply:
            reply.read()
        self.assertEqual(len(self.proxy.seen), 1)
        self.assertEqual(self.target.seen, [])

    def test_guarded_opener_goes_direct(self):
        self._assert_direct(lambda: netguard.opener().open(self._request(), timeout=5))

    def test_localhost_goes_direct(self):
        self._assert_direct(lambda: netguard.opener().open(self._request("localhost"), timeout=5))

    def test_installed_urlopen_goes_direct(self):
        netguard.install()
        self._assert_direct(lambda: urllib.request.urlopen(self._request(), timeout=5))

    def test_any_opener_goes_direct_after_install(self):
        netguard.install()
        self._assert_direct(lambda: urllib.request.build_opener().open(self._request(), timeout=5))


if __name__ == "__main__":
    unittest.main()
