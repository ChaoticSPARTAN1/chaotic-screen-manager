# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""import_jsaux_zip size/ratio caps and the manifest-only upstream/ install.  Scratch dirs only."""
from __future__ import annotations

import contextlib
import hashlib
import io
import importlib.util
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from chaotic_eink import install

from ._support import REPO


def _load_tool():
    spec = importlib.util.spec_from_file_location("import_jsaux_zip_under_test", REPO / "tools/import_jsaux_zip.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ZipImportLimits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.tool = _load_tool()
        self.upstream = root / "upstream"
        self.upstream.mkdir()
        self.tool.UPSTREAM = self.upstream
        self.tool.MANIFEST = self.upstream / "UPSTREAM.json"
        self.tool.COMPAT = root / "compat.json"
        self.zip = root / "JSAUX.zip"

        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def tearDown(self):
        self.tmp.cleanup()

    def _make(self, files: dict[str, bytes]):
        self.tool.MANIFEST.write_text(json.dumps(
            {"files": {rel: hashlib.sha256(blob).hexdigest() for rel, blob in files.items()}}))
        with zipfile.ZipFile(self.zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("JSAUX-E-INK-V1.3-Installer/SHA256SUMS", "")
            for rel, blob in files.items():
                archive.writestr("JSAUX-E-INK-V1.3-Installer/" + self.tool.PAYLOAD + rel, blob)

    def _written(self) -> list[str]:
        return sorted(str(p.relative_to(self.upstream)) for p in self.upstream.rglob("*")
                      if p.is_file() and p.name != "UPSTREAM.json")

    def test_matching_zip_imports(self):
        self._make({"main.py": b"print('hi')\n" * 50, "assets/a.json": os.urandom(4096)})
        self.assertEqual(self.tool.import_zip(self.zip), 0)
        self.assertEqual(self._written(), ["assets/a.json", "main.py"])

    def test_oversized_member_is_refused_before_reading(self):
        self.tool.MAX_MEMBER_BYTES = 1000
        self._make({"main.py": os.urandom(2000)})
        self.assertEqual(self.tool.import_zip(self.zip), 2)
        self.assertEqual(self._written(), [])

    def test_bomb_ratio_is_refused(self):
        self._make({"main.py": b"\0" * (4 * 1024 * 1024)})   # deflates ~1000:1
        info = zipfile.ZipFile(self.zip).getinfo("JSAUX-E-INK-V1.3-Installer/" + self.tool.PAYLOAD + "main.py")
        self.assertIn("ratio", self.tool.member_problem(info))
        self.assertEqual(self.tool.import_zip(self.zip), 2)
        self.assertEqual(self._written(), [])


class UpstreamInstallSet(unittest.TestCase):
    def test_only_manifest_files_readme_and_manifest_are_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "upstream", Path(tmp) / "app" / "upstream"
            (src / "assets").mkdir(parents=True)
            dst.parent.mkdir()
            for rel in ("main.py", "assets/x.png", "README.md", "stray.py", "assets/stray.so"):
                (src / rel).write_text(rel)
            os.symlink(src / "main.py", src / "linked.py")
            (src / "UPSTREAM.json").write_text(json.dumps(
                {"files": {"main.py": "-", "assets/x.png": "-", "linked.py": "-", "not-imported-yet.py": "-"}}))
            install._copy_upstream(src, dst)
            got = sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file())
            self.assertEqual(got, ["README.md", "UPSTREAM.json", "assets/x.png", "main.py"])

    def test_escaping_manifest_path_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "upstream"
            src.mkdir()
            for bad in ("../evil.py", "/etc/passwd", "a/../../b"):
                with self.subTest(bad=bad):
                    (src / "UPSTREAM.json").write_text(json.dumps({"files": {bad: "-"}}))
                    with self.assertRaises(SystemExit):
                        install.upstream_members(src)

    def test_repo_upstream_installs_every_listed_file(self):
        members = set(install.upstream_members(REPO / "upstream"))
        listed = set(json.loads((REPO / "upstream/UPSTREAM.json").read_text())["files"])
        present = {rel for rel in listed if (REPO / "upstream" / rel).is_file()}
        self.assertEqual(members - {"UPSTREAM.json", "README.md"}, present)


if __name__ == "__main__":
    unittest.main()
