# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Upstream tracking summary. Never reads ~/homebrew; never installs anything."""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FORK_COMMIT = "fb46dc8"


def _app_root() -> Path:
    return REPO_ROOT


def status(paths, runner, check: bool = False) -> dict:
    root = _app_root()
    baseline = (root / "upstream/baseline/CURRENT")
    current = baseline.read_text().strip() if baseline.exists() else None
    installed = None
    try:
        rel = json.loads(paths.stock_release_json.read_text())
        installed = rel.get("version")
        installed_build = rel.get("build")
    except (OSError, ValueError):
        installed_build = None
    r = runner.run(["systemctl", "cat", "plugin_loader.service"], timeout=5)
    decky_present = r.ok
    out = {"baseline": current, "installed_stock": installed, "installed_build": installed_build,
           "fork_commit": FORK_COMMIT, "decky_present": decky_present,
           "note": None if decky_present else "official installer requires Decky; stock fallback pinned at V1.3",
           "matches_baseline": installed == current if installed and current else None}
    if check:
        script = root / "upstream/check.sh"
        res = runner.run(["/bin/sh", str(script)], timeout=120)
        out["check"] = {"ok": res.ok, "output": (res.text + res.err)[-4000:]}
    return out
