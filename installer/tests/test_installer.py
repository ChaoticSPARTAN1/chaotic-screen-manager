# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Installer logic: setup.sh arguments, progress mapping, review text, read-only checks."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from chaotic_installer import checks, plan

REPO = Path(__file__).resolve().parents[2]


class DesktopLauncher(unittest.TestCase):
    @unittest.skipUnless(shutil.which("gio"), "GIO desktop launcher unavailable")
    def test_launches_sibling_script_from_path_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix="installer check ") as folder:
            desktop = Path(folder) / "Install Chaotic.desktop"
            shutil.copy2(REPO / desktop.name, desktop)
            script = desktop.with_name("install-gui.sh")
            script.write_text('#!/bin/sh\n: > "$0.started"\n')
            script.chmod(0o755)
            result = subprocess.run(["gio", "launch", str(desktop)], cwd="/", capture_output=True,
                                    text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            marker = desktop.with_name("install-gui.sh.started")
            deadline = time.monotonic() + 3
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker.exists(), result.stderr)


class Plan(unittest.TestCase):
    def test_default_args(self):
        c = plan.Choices(eink_zip="/z.zip")
        self.assertEqual(plan.setup_args(c),
                         ["--yes", "--only", "eink,pixel,launcher", "--eink-zip", "/z.zip", "--steam-shortcut"])

    def test_pixel_only_no_steam_no_takeover_with_agents(self):
        c = plan.Choices(eink=False, steam_shortcut=False, takeover=False, agents=True, agent_permissions="full")
        self.assertEqual(plan.setup_args(c), ["--yes", "--only", "pixel,launcher", "--no-takeover", "--agents",
                                              "--agent-permissions", "full"])

    def test_steps_follow_choices(self):
        ids = [s[0] for s in plan.steps_for(plan.Choices(eink=False, steam_shortcut=False))]
        self.assertEqual(ids, ["check", "pixel", "launcher", "done"])

    def test_every_setup_section_maps_to_a_step(self):
        """setup.sh's '== title' headers drive the progress list: they must all be recognised."""
        titles = re.findall(r'^\s*say "([^"$]+)', (REPO / "setup.sh").read_text(), re.M)
        self.assertGreaterEqual(len(titles), 6)
        for t in titles:
            self.assertIsNotNone(plan.step_for_line(f"== {t}", plan.STEPS), t)
        self.assertIsNone(plan.step_for_line("+ something", plan.STEPS))

    def test_review_mentions_steam_restart_only_when_chosen(self):
        with_steam = " ".join(t for _h, t in plan.review(plan.Choices()))
        without = " ".join(t for _h, t in plan.review(plan.Choices(steam_shortcut=False)))
        self.assertIn("Steam closes and reopens", with_steam)
        self.assertNotIn("Steam closes", without)

    def test_setup_accepts_the_generated_arguments(self):
        """A dry run of setup.sh with every option the GUI can produce: parses and changes nothing."""
        args = plan.setup_args(plan.Choices(eink=False, takeover=False, agents=True, theme="system"))
        args = [a for a in args if a != "--yes"] + ["--dry-run"]
        r = subprocess.run([str(REPO / "setup.sh"), *args], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing was changed", r.stdout)


class Checks(unittest.TestCase):
    def test_pixel_detection_from_sysfs(self):
        with tempfile.TemporaryDirectory(prefix="ci-") as d:
            dev = Path(d) / "1-4"
            dev.mkdir()
            (dev / "idVendor").write_text("1a86\n")
            (dev / "idProduct").write_text("7523\n")
            self.assertTrue(checks.pixel_plugged(d))
            (dev / "idProduct").write_text("0001\n")
            self.assertFalse(checks.pixel_plugged(d))

    def test_gaming_mode(self):
        self.assertTrue(checks.gaming_mode({"XDG_CURRENT_DESKTOP": "gamescope"}))
        self.assertFalse(checks.gaming_mode({"XDG_CURRENT_DESKTOP": "KDE"}))

    def test_os_release(self):
        with tempfile.TemporaryDirectory(prefix="ci-") as d:
            p = Path(d) / "os-release"
            p.write_text('NAME="SteamOS"\nID=steamos\nVERSION_ID=3.9.5\n')
            self.assertEqual(checks.os_release(str(p))["VERSION_ID"], "3.9.5")

    def test_find_zips_newest_first(self):
        with tempfile.TemporaryDirectory(prefix="ci-") as d:
            dl = Path(d) / "Downloads"
            dl.mkdir()
            old, new = dl / "JSAUX-E-INK-V1.2-Installer.zip", dl / "JSAUX-E-INK-V1.3-Installer.zip"
            old.write_text("a")
            new.write_text("b")
            os.utime(old, (1, 1))
            self.assertEqual(checks.find_zips(Path(d))[0], new)

    def test_blocked_only_by_blocking_failures(self):
        m = checks.Machine(checks=[checks.Check("bt", "Bluetooth", checks.WARN, "off")])
        self.assertFalse(m.blocked)
        m.checks.append(checks.Check("user", "User", checks.FAIL, "root", blocking=True))
        self.assertTrue(m.blocked)


if __name__ == "__main__":
    unittest.main()
