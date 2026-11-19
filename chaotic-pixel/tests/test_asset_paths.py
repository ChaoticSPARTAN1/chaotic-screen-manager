# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Security: asset names and upload paths cannot reach files elsewhere."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from tests import _util  # noqa: F401
from chaotic_pixel.core.assets import NAME_RE, AssetStore, inside
from chaotic_pixel.core.registry import OpError


class AssetPaths(unittest.TestCase):
    def test_inside_resolves_dot_dot_and_symlinks(self):
        with tempfile.TemporaryDirectory(prefix="cp-") as d:
            up = Path(d) / "upload"
            up.mkdir()
            secret = Path(d) / "secret"
            secret.write_text("x")
            self.assertFalse(inside(str(up) + "/../secret", up))
            (up / "link").symlink_to(secret)
            self.assertFalse(inside(up / "link", up))
            (up / "ok.png").write_text("x")
            self.assertTrue(inside(up / "ok.png", up))

    def test_names_cannot_traverse(self):
        for bad in ("../../.claude", "..", ".hidden", "a/b", ""):
            self.assertFalse(NAME_RE.match(bad), bad)
        self.assertTrue(NAME_RE.match("cat.v2"))

    def test_delete_rejects_traversal(self):
        store = AssetStore.__new__(AssetStore)
        store.dir = Path("/nonexistent-assets")
        store._cache = {}
        with self.assertRaises(OpError):
            store.delete("../../../../.claude")
        self.assertIsNone(store.load_content("../x"))


if __name__ == "__main__":
    unittest.main()
