# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Download trust (sha256 + host) and the maintainer dev-root guess.  No network: fake openers only."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chaotic_eink import paths, runtime
from chaotic_eink.wheel_fetch import FetchError, PackageIndex, ReleaseFile

from ._support import env

WHEEL = "demo-1.0-py3-none-any.whl"
BODY = b"not really a wheel"
GOOD_SHA = hashlib.sha256(BODY).hexdigest()
GOOD_URL = "https://files.pythonhosted.org/packages/aa/bb/" + WHEEL


def _index(body: bytes = BODY) -> PackageIndex:
    return PackageIndex(opener=lambda url, timeout: body)


class DownloadTrust(unittest.TestCase):
    def test_good_release_downloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = _index()
            path = index.download(ReleaseFile(WHEEL, GOOD_URL, GOOD_SHA), Path(tmp))
            self.assertEqual(path.read_bytes(), BODY)
            self.assertEqual(index.attempts, 1)

    def test_empty_or_bogus_digest_is_refused_before_any_fetch(self):
        for digest in ("", "0", "zz" * 32):
            with self.subTest(digest=digest), tempfile.TemporaryDirectory() as tmp:
                index = _index()
                with self.assertRaisesRegex(FetchError, "sha256"):
                    index.download(ReleaseFile(WHEEL, GOOD_URL, digest), Path(tmp))
                self.assertEqual(index.attempts, 0)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_foreign_host_is_refused(self):
        for url in ("https://evil.example/" + WHEEL, "http://files.pythonhosted.org/x/" + WHEEL,
                    "https://files.pythonhosted.org.evil.example/" + WHEEL, "file:///tmp/" + WHEEL):
            with self.subTest(url=url), tempfile.TemporaryDirectory() as tmp:
                index = _index()
                with self.assertRaisesRegex(FetchError, "host"):
                    index.download(ReleaseFile(WHEEL, url, GOOD_SHA), Path(tmp))
                self.assertEqual(index.attempts, 0)

    def test_mismatch_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(FetchError, "mismatch"):
                _index(b"tampered").download(ReleaseFile(WHEEL, GOOD_URL, GOOD_SHA), Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_path_like_filename_is_refused(self):
        for name in ("../" + WHEEL, "sub/" + WHEEL, ".hidden.whl", ""):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaisesRegex(FetchError, "filename"):
                    _index().download(ReleaseFile(name, GOOD_URL, GOOD_SHA), Path(tmp))

    def test_private_python_prefix_is_opt_in(self):
        url = runtime.PRIVATE_PYTHON_URL_PREFIX + "20261110/cpython.tar.gz"
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FetchError):
                _index().download(ReleaseFile("cpython.tar.gz", url, GOOD_SHA), Path(tmp))
            path = _index().download(ReleaseFile("cpython.tar.gz", url, GOOD_SHA), Path(tmp),
                                     allowed_url_prefixes=(runtime.PRIVATE_PYTHON_URL_PREFIX,))
            self.assertTrue(path.is_file())

    def test_resolver_notes_a_refused_wheel_and_keeps_going(self):
        """Fake PyPI metadata with an empty digest: the name stays unresolved, nothing is written."""
        fake = {"releases": {"1.0": [{"filename": WHEEL, "url": GOOD_URL, "digests": {"sha256": ""}}]}}
        index = PackageIndex(opener=lambda url, timeout: json.dumps(fake).encode() if url.endswith("/json") else BODY)
        sel = runtime.Selection("cp314", {}, ["demo"])
        with tempfile.TemporaryDirectory() as tmp, env(CHAOTIC_EINK_HOME=tmp):
            notes = runtime.resolve_network(sel, index, lock={"fetched": []}, upgrade=False, glibc=(2, 35))
            self.assertEqual(sel.unresolved, ["demo"])
            self.assertTrue(any("download refused" in n for n in notes), notes)
            self.assertFalse(any(Path(tmp).rglob("*.whl")))


class DevRootGuess(unittest.TestCase):
    def _layout(self, tmp: Path) -> Path:
        root = tmp / "decky"
        (root / "E-Ink").mkdir(parents=True)
        (root / "Chaotic" / "chaotic-eink").mkdir(parents=True)
        script = root / "update-jsaux-sources.sh"
        script.write_text("#!/bin/sh\n")
        os.chmod(root, 0o755)
        os.chmod(script, 0o755)
        return root

    def _guess(self, root: Path):
        with env(CHAOTIC_EINK_DEV_ROOT=None, CHAOTIC_EINK_REPO=str(root / "Chaotic" / "chaotic-eink")):
            return paths._dev_root()

    def test_own_private_layout_is_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._layout(Path(tmp))
            self.assertEqual(self._guess(root), root)

    def test_group_or_other_writable_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._layout(Path(tmp))
            for target, mode in ((root, 0o777), (root, 0o775), (root / "update-jsaux-sources.sh", 0o757)):
                with self.subTest(target=target.name, mode=oct(mode)):
                    os.chmod(target, mode)
                    self.assertIsNone(self._guess(root))
                    os.chmod(target, 0o755)
            self.assertEqual(self._guess(root), root)

    def test_symlinked_or_non_executable_script_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._layout(Path(tmp))
            script = root / "update-jsaux-sources.sh"
            os.chmod(script, 0o644)
            self.assertIsNone(self._guess(root))
            script.unlink()
            real = Path(tmp) / "real.sh"
            real.write_text("#!/bin/sh\n")
            os.chmod(real, 0o755)
            script.symlink_to(real)
            self.assertIsNone(self._guess(root))

    def test_foreign_owner_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._layout(Path(tmp))
            with mock.patch.object(paths.os, "getuid", return_value=os.getuid() + 1):
                self.assertIsNone(self._guess(root))

    def test_explicit_env_always_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._layout(Path(tmp))
            os.chmod(root, 0o777)
            with env(CHAOTIC_EINK_DEV_ROOT=str(root)):
                self.assertEqual(paths._dev_root(), root)
                self.assertEqual(paths.UPDATER, root / "update-jsaux-sources.sh")
            os.chmod(root, 0o755)


if __name__ == "__main__":
    unittest.main()
