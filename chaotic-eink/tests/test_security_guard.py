# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Pure checks of the local-request guard (security hardening 2026-11-15)."""
from __future__ import annotations

import unittest

from chaotic_eink.daemon import request_allowed


class LocalRequestGuard(unittest.TestCase):
    def test_native_clients_pass(self):
        for host in ("127.0.0.1:39162", "localhost:39162", "[::1]:39162"):
            self.assertEqual(request_allowed(host, None, "POST", "application/json"), (True, ""))
        self.assertTrue(request_allowed("127.0.0.1:39162", None, "GET", "")[0])

    def test_browser_and_rebinding_blocked(self):
        self.assertEqual(request_allowed("evil.example:39162", None, "GET", ""), (False, "bad_host"))
        self.assertEqual(request_allowed("", None, "GET", ""), (False, "bad_host"))
        self.assertEqual(request_allowed("127.0.0.1:39162", "https://evil.example", "POST", "application/json"),
                         (False, "browser_origin"))
        self.assertEqual(request_allowed("127.0.0.1:39162", "null", "GET", ""), (False, "browser_origin"))
        self.assertEqual(request_allowed("127.0.0.1:39162", None, "POST", "text/plain"), (False, "json_required"))

    def test_own_album_page_passes(self):
        """The album manager page is served by the daemon itself: same-origin only."""
        host = "127.0.0.1:39162"
        self.assertEqual(request_allowed(host, f"http://{host}", "POST", "application/json"), (True, ""))
        self.assertEqual(request_allowed(host, "http://localhost:39162", "POST", "application/json"),
                         (False, "browser_origin"))
        self.assertEqual(request_allowed(host, "http://127.0.0.1:39152", "GET", ""), (False, "browser_origin"))

    def test_uploads_need_the_custom_header(self):
        host = "127.0.0.1:39162"
        self.assertEqual(request_allowed(host, f"http://{host}", "POST", "image/jpeg"), (False, "json_required"))
        self.assertEqual(request_allowed(host, f"http://{host}", "POST", "image/jpeg", upload=True), (True, ""))
        self.assertEqual(request_allowed(host, "https://evil.example", "POST", "image/jpeg", upload=True),
                         (False, "browser_origin"))
        self.assertEqual(request_allowed("evil.example:39162", None, "POST", "image/jpeg", upload=True),
                         (False, "bad_host"))


if __name__ == "__main__":
    unittest.main()

    def test_other_sites_cannot_open_or_embed_the_page(self):
        """A top-level navigation or <img> from another site carries no Origin, only Sec-Fetch-Site."""
        host = "127.0.0.1:39162"
        for site in ("cross-site", "same-site", "Cross-Site"):
            self.assertEqual(request_allowed(host, None, "GET", "", fetch_site=site), (False, "browser_site"))
        for site in ("same-origin", "none", None):
            self.assertTrue(request_allowed(host, None, "GET", "", fetch_site=site)[0], site)
