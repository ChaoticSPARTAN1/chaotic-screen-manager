# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Stock coverage (7.1 test 3), UI coverage (7.1 test 2) and the upstream tooling."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from tests import _util
from chaotic_pixel.core.config import SETTINGS_SCHEMA
from chaotic_pixel.core.schema import SchemaError, validate
from chaotic_pixel.ops import load_all

REG = load_all()
UP = _util.ROOT / "upstream"
BASE = UP / "baseline/V1.3"
MAP = json.loads((UP / "stock_surface_map.json").read_text())


def _flatten(obj, prefix=""):
    out = []
    for k, v in obj.items():
        p = f"{prefix}.{k}" if prefix else k
        out += _flatten(v, p) if isinstance(v, dict) and v else [p]
    return out


def _covered(key: str, section: dict) -> bool:
    if key in section:
        return True
    return any(k.endswith(".*") and key.startswith(k[:-1]) for k in section)


def _setting_exists(path: str) -> dict | None:
    cur = SETTINGS_SCHEMA
    for part in path.split("."):
        cur = (cur.get("properties") or {}).get(part)
        if cur is None:
            return None
    return cur


class StockCoverageTests(unittest.TestCase):
    def fp(self):
        return json.loads((BASE / "fingerprint.json").read_text())

    def test_every_baseline_route_rpc_and_key_is_mapped(self):
        fp = self.fp()
        for r in fp["routes"]:
            self.assertTrue(_covered(r, MAP["routes"]), f"route {r} unmapped")
        for f in fp.get("plugin_functions", []):
            if not f.startswith("_"):
                self.assertTrue(_covered(f, MAP["rpcs"]), f"rpc {f} unmapped")
        display = json.loads((BASE / "settings-display.json").read_text())
        refresh = json.loads((BASE / "settings-refresh.json").read_text())
        for k in _flatten(display):
            self.assertTrue(_covered(k, MAP["settings_keys"]), f"settings key {k} unmapped")
        for k in _flatten(refresh):
            self.assertTrue(_covered(":39054/" + k, MAP["settings_keys"]), f"refresh key {k} unmapped")
        self.assertEqual(len(MAP["ui_controls"]), 7)

    def test_entries_name_real_ops_params_and_settings(self):
        for section in ("routes", "rpcs", "settings_keys"):
            for key, entry in MAP[section].items():
                if "not_ported" in entry:
                    self.assertTrue(entry["not_ported"], key)
                    continue
                for name in entry.get("ops") or [entry["op"]]:
                    self.assertIn(name, REG, f"{section}/{key} -> {name}")
                    if "params" in entry and name == (entry.get("ops") or [entry.get("op")])[0]:
                        params = dict(entry["params"])
                        try:
                            validate(REG.get(name).params, params)
                        except SchemaError as exc:
                            self.fail(f"{section}/{key}: params {params} invalid for {name}: {exc}")
                if "setting" in entry:
                    self.assertIsNotNone(_setting_exists(entry["setting"]), f"{key} -> {entry['setting']}")

    def test_enum_covers_baseline_values(self):
        effects = self.fp()["ambient_effects"]
        enum = _setting_exists("ambient.effect")["enum"]
        self.assertEqual(sorted(set(effects) - set(enum)), [])

    def test_doctored_fingerprint_fails_until_mapped(self):
        fp = self.fp()
        fp["routes"].append("/v1/new/thing")
        self.assertFalse(all(_covered(r, MAP["routes"]) for r in fp["routes"]))


class FingerprintToolTests(unittest.TestCase):
    def test_diff_reports_changes(self):
        import subprocess
        tmp = _util.mkdtemp(self)
        new = tmp / "new"
        shutil.copytree(BASE, new)
        fp = json.loads((new / "fingerprint.json").read_text())
        fp["routes"].append("/v1/new/thing")
        fp["ambient_effects"].append("sparkle")
        (new / "fingerprint.json").write_text(json.dumps(fp))
        p = subprocess.run(["python3", str(UP / "fingerprint.py"), "--diff", str(BASE), str(new)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 1)
        self.assertIn("/v1/new/thing", p.stdout)
        self.assertIn("sparkle", p.stdout)
        p = subprocess.run(["python3", str(UP / "fingerprint.py"), "--diff", str(BASE), str(BASE)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.strip().splitlines()[-1]), (0, "no change"))

    def test_package_fingerprint_reads_only(self):
        import subprocess
        tmp = _util.mkdtemp(self)
        pkg = tmp / "pkg"
        (pkg / "app").mkdir(parents=True)
        (pkg / "install-matrixlink.sh").write_text("#!/bin/sh\nsystemctl cat plugin_loader.service || exit 1\n"
                                                   "touch /tmp/SHOULD-NOT-RUN\n")
        (pkg / "app/jsaux-matrix-daemon").write_bytes(b"\x7fELF.../v1/device\x00/v1/brand/new\x00")
        p = subprocess.run(["python3", "-I", str(UP / "fingerprint.py"), "--package", str(pkg), "--out", str(tmp / "o")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads((tmp / "o/fingerprint.json").read_text())
        self.assertIn("/v1/brand/new", out["routes"])
        self.assertTrue(out["installer_requires_decky"])

    def test_upstream_status_without_decky(self):
        from chaotic_pixel.core.spawn import FakeRunner, Result
        from chaotic_pixel.paths import Paths
        from chaotic_pixel import upstream
        runner = FakeRunner(script={("systemctl", "cat", "plugin_loader.service"): Result(1)})
        st = upstream.status(Paths.from_env(), runner)
        self.assertEqual(st["note"], "official installer requires Decky; stock fallback pinned at V1.3")
        self.assertEqual(st["baseline"], "V1.3")


class UiCoverageTests(unittest.TestCase):
    """The UI is a thin client: only /v1/op/<registered op>, /v1/upload/ and fixed GET routes."""

    def test_request_targets(self):
        web = _util.SRC / "chaotic_pixel/ui/web"
        js = (web / "app.js").read_text()
        html = (web / "index.html").read_text()
        for name in re.findall(r"\bop\(\s*\"([a-z_]+)\"", js):
            self.assertIn(name, REG, f"UI calls unknown op {name}")
        targets = re.findall(r"(?:fetch|EventSource)\(\s*(\"[^\"]*\"|'[^']*'|`[^`]*`)", js)
        allowed = ("/v1/op/", "/v1/upload/", "/v1/events", "/v1/preview.png", "/health", "/v1/status", "/v1/ops",
                   "/v1/pad-test")
        for t in targets:
            self.assertTrue(t.strip("\"'`").startswith(allowed), f"UI request target {t}")
        self.assertNotIn("XMLHttpRequest", js)
        for src in re.findall(r"src=\"([^\"]+)\"", html) + re.findall(r"href=\"([^\"]+)\"", html):
            self.assertFalse(src.startswith(("http:", "https:", "//")), f"external resource {src}")
        self.assertNotRegex(js, r"https?://(?!127\.0\.0\.1)")

    def test_keyboard_and_gamepad_paths_exist(self):
        js = (_util.SRC / "chaotic_pixel/ui/web/app.js").read_text()
        for needle in ("ArrowLeft", "Escape", "PageDown", "getGamepads", "fs_browse", "asset_thumbnails"):
            self.assertIn(needle, js)

    def test_pad_replay_is_gated_and_no_global_test_hook(self):
        js = (_util.SRC / "chaotic_pixel/ui/web/app.js").read_text()
        html = (_util.SRC / "chaotic_pixel/ui/web/index.html").read_text()
        self.assertNotRegex(js, r"window\.__\w+\s*=", "no global test hook (any page script could call it)")
        replay = js[js.index('.get("pad")'):]
        self.assertLess(replay.index('fetch("/v1/pad-test")'), replay.index("padAction("),
                        "?pad= replays only after the daemon says it is in test mode")
        self.assertIn("mode.enabled !== true", replay)
        # CSP script-src 'self': no inline scripts or inline event handlers
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)")
        self.assertNotRegex(html, r"\son[a-z]+\s*=")


if __name__ == "__main__":
    unittest.main()
