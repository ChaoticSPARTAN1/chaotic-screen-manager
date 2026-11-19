# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Vendored-tree integrity, the overlay contract, and static safety rules."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import unittest
import zipfile
from pathlib import Path

from chaotic_eink import contracts
from chaotic_eink.tools import upstream_sync

from ._support import REPO

UPSTREAM = REPO / "upstream"
# tests run with a private HOME; tools/hermetic/run.sh passes the real package path through
PACKAGE = Path(os.environ.get("CHAOTIC_TEST_JSAUX_EINK_ZIP")
               or Path.home() / "Downloads/JSAUX-E-INK-V1.3-Installer.zip")


class UpstreamPristine(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((UPSTREAM / "UPSTREAM.json").read_text())

    def test_every_file_matches_its_recorded_hash(self):
        for rel, sha in self.doc["files"].items():
            with self.subTest(rel=rel):
                self.assertEqual(hashlib.sha256((UPSTREAM / rel).read_bytes()).hexdigest(), sha)

    def test_no_stray_files_bytecode_or_py_modules(self):
        listed = set(self.doc["files"]) | {"UPSTREAM.json", "README.md"}   # README: public-repo placeholder
        present = {str(p.relative_to(UPSTREAM)) for p in UPSTREAM.rglob("*") if p.is_file()}
        self.assertEqual(present - listed, set())
        self.assertFalse((UPSTREAM / "py_modules").exists())
        self.assertFalse(list(UPSTREAM.rglob("__pycache__")))

    def test_recorded_hashes_equal_the_package_sha256sums(self):
        if not PACKAGE.exists():
            self.skipTest("official package zip not present")
        pkg = upstream_sync.read_package(PACKAGE)
        for rel, sha in self.doc["files"].items():
            self.assertEqual(pkg.sums[upstream_sync.PAYLOAD + rel], sha, rel)

    def test_exclusions_and_deviation_are_recorded(self):
        self.assertIn("py_modules/xml/", self.doc["excluded"])
        self.assertIn("py_modules/bin/", self.doc["excluded"])
        self.assertIn("h11", self.doc["deviations"])
        self.assertIn("agent_codex.py", self.doc["license_flags"])


class Contract(unittest.TestCase):
    def test_overlay_contract_holds_on_vendored_upstream(self):
        self.assertEqual(contracts.check_upstream_tree(UPSTREAM), [])

    def test_ble_touchpoints_are_all_in_overridden_or_guarded_methods(self):
        tree = contracts.parse(UPSTREAM / "main.py")
        points = contracts.ble_touchpoints(tree)
        self.assertGreaterEqual(len(points), 8, "the ast walk must actually find bleak/bluetoothctl uses")
        self.assertEqual(contracts.ble_touchpoint_violations(tree), [])

    def test_contract_catches_a_renamed_symbol(self):
        source = (UPSTREAM / "main.py").read_text().replace("def _target_refresh_key(", "def _renamed_key(")
        import tempfile
        tmp = Path(tempfile.mkdtemp(prefix="contract-"))
        try:
            for rel in ("eink_daemon.py", "daemon_client.py", "desktop_app.py", "desktop_controller.py",
                        "desktop_i18n.py", "agent_status.py", "eink_display.py"):
                (tmp / rel).write_bytes((UPSTREAM / rel).read_bytes())
            (tmp / "main.py").write_text(source)
            self.assertIn("main._target_refresh_key missing", contracts.check_upstream_tree(tmp))
        finally:
            for file in tmp.glob("*"):
                file.unlink()
            tmp.rmdir()

    def test_send_path_audit_finds_set_module_data(self):
        reaching = contracts.send_path_methods(contracts.parse(UPSTREAM / "main.py"))
        self.assertIn("set_module_data", reaching)
        self.assertIn("refresh_now", reaching)
        self.assertNotIn("get_status", reaching)


class StaticSafety(unittest.TestCase):
    SOURCES = sorted((REPO / "chaotic_eink").rglob("*.py"))

    def _constants(self, path: Path):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                yield node.value

    def test_never_names_the_gamescope_stats_fifo(self):
        for path in self.SOURCES:
            for value in self._constants(path):
                for banned in ("gamescope-stats", "stats.pipe", "startup.socket"):
                    self.assertNotIn(banned, value, f"{path.name} mentions {banned}")

    def test_never_stops_or_uninstalls_decky(self):
        for path in self.SOURCES:
            text = path.read_text()
            for banned in ("plugin_loader", "decky-loader", "homebrew/services"):
                self.assertNotIn(banned, text, f"{path.name} references {banned}")

    def test_homebrew_only_in_the_importer_and_stock_checks(self):
        allowed = {"paths.py", "handoff.py", "doctor.py", "game.py"}
        offenders = [p.name for p in self.SOURCES if "homebrew" in p.read_text() and p.name not in allowed]
        self.assertEqual(offenders, [])

    def test_never_uses_bypass_flags_or_sudo(self):
        for path in self.SOURCES:
            for value in self._constants(path):
                self.assertNotIn("--dangerously-bypass-hook-trust", value)
                if path.name == "upstream_sync.py":
                    continue  # its review greps staged code *for* these words
                self.assertNotIn("pkexec", value)
                self.assertFalse(value.strip().startswith("sudo "), path.name)

    def test_menu_image_extensions_equal_upstream(self):
        from chaotic_eink.menu import PHOTO_FRAME_IMAGE_EXTENSIONS
        tree = contracts.parse(UPSTREAM / "main.py")
        for node in tree.body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PHOTO_FRAME_IMAGE_EXTENSIONS":
                upstream = set(ast.literal_eval(node.value.args[0]))
        self.assertEqual(set(PHOTO_FRAME_IMAGE_EXTENSIONS), upstream)

    def test_repo_has_no_bytecode(self):
        self.assertFalse([p for p in REPO.rglob("__pycache__") if ".git" not in p.parts])


class UpstreamStage(unittest.TestCase):
    def test_staging_the_installed_version_reviews_as_unchanged(self):
        if not PACKAGE.exists():
            self.skipTest("official package zip not present")
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            from ._support import env
            with env(CHAOTIC_EINK_HOME=tmp):
                staging = upstream_sync.stage(PACKAGE, Path(tmp) / "staging")
                review = upstream_sync.review(staging, REPO)
                self.assertIn("- no changes", review)
                self.assertIn("all overlay symbols present", review)
                self.assertEqual(upstream_sync.last_staged(), staging)

    def test_tampered_package_is_rejected(self):
        if not PACKAGE.exists():
            self.skipTest("official package zip not present")
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(PACKAGE) as src, zipfile.ZipFile(bad, "w") as dst:
                for info in src.infolist():
                    data = src.read(info)
                    if info.filename.endswith("payload/jsaux-eink-display/main.py"):
                        data += b"\n# tampered\n"
                    dst.writestr(info, data)
            pkg = upstream_sync.read_package(bad)
            self.assertTrue(any("main.py" in p for p in upstream_sync.verify_package(pkg)))
