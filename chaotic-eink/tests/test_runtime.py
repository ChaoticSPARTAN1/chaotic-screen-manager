# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Runtime sites and the heal ladder, on real builds from the vendored wheelhouse."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from chaotic_eink import health, paths, runtime
from chaotic_eink.wheel_fetch import PackageIndex

from . import hermetic
from ._support import BASE, PYTHON, REPO, ScratchHome, env, needs_site

UNROUTABLE = "http://192.0.2.1:9"
STRIP = ("aiohttp", "dbus_fast", "frozenlist", "multidict", "propcache", "yarl")


def _so_files(site: Path, package: str) -> list:
    return list((site / package).rglob("*.so")) if (site / package).exists() else []


@needs_site
class Ladder(unittest.TestCase):
    def test_offline_fresh_build_makes_zero_fetch_attempts(self):
        with ScratchHome(copy_install=True):
            index = PackageIndex(UNROUTABLE)
            result = runtime.ensure_system_site(PYTHON, "cp%d%d" % sys.version_info[:2], index=index)
            self.assertTrue(result.built)
            self.assertEqual(index.attempts, 0)
            self.assertTrue((result.site / runtime.STAMP_FILE).exists())
            self.assertEqual(runtime.current_site(result.abi), result.site)
            again = runtime.ensure_system_site(PYTHON, result.abi, index=index)
            self.assertFalse(again.built)  # fast path

    def test_stripped_site_probes_clean(self):
        with ScratchHome(copy_install=True):
            abi = "cp%d%d" % sys.version_info[:2]
            sel = runtime.select_offline(abi, force_pure=runtime.NATIVE_NAMES)
            self.assertEqual(len(sel.degraded()), 6)
            target = paths.runtime_dir() / "stripped-test"
            runtime.build_site(sel, target)
            for package in STRIP:
                self.assertEqual(_so_files(target, package), [], package)
            self.assertTrue(_so_files(target, "PIL"), "Pillow keeps its natives")
            result = runtime.probe(target, python=PYTHON, stage=2)
            self.assertTrue(result.ok, result.error)

    def test_render_probe_catches_a_pillow_without_getdata(self):
        with ScratchHome(copy_install=True):
            abi = "cp%d%d" % sys.version_info[:2]
            target = paths.runtime_dir() / "probe-break"
            runtime.build_site(runtime.select_offline(abi), target)
            self.assertTrue(runtime.probe(target, python=PYTHON, stage=2).ok)
            with env(CHAOTIC_EINK_PROBE_BREAK="getdata"):
                broken = runtime.probe(target, python=PYTHON, stage=2)
            self.assertFalse(broken.ok)
            self.assertEqual(broken.stage, 2)
            self.assertIn("getdata", broken.error)

    def test_failed_build_never_moves_the_pointer(self):
        with ScratchHome(copy_install=True):
            abi = "cp%d%d" % sys.version_info[:2]
            good = runtime.ensure_system_site(PYTHON, abi, index=PackageIndex(UNROUTABLE)).site
            with env(CHAOTIC_EINK_PROBE_BREAK="getdata"):
                with self.assertRaises(runtime.RuntimeUnavailable):
                    runtime.ensure_system_site(PYTHON, abi, force_slow=True, index=None)
            self.assertEqual(runtime.current_site(abi), good)
            self.assertFalse(list(paths.runtime_dir().glob(".tmp-*")))

    def test_unknown_abi_offline_names_only_pillow(self):
        with ScratchHome(copy_install=True):
            (paths.config_dir() / "chaotic.json").write_text(json.dumps({"private_python": "off"}))
            with env(CHAOTIC_EINK_FAKE_ABI="cp399", CHAOTIC_EINK_OFFLINE="1"):
                with self.assertRaises(runtime.RuntimeUnavailable) as caught:
                    runtime.ensure_runtime("daemon")
            self.assertEqual(caught.exception.unresolved, ["pillow"])
            state = health.read()
            self.assertFalse(state["ok"])
            self.assertEqual(state["sections"]["runtime"]["unresolved"], ["pillow"])

    def test_private_python_rung_with_fake_interpreter(self):
        with ScratchHome(copy_install=True):
            with env(CHAOTIC_EINK_FAKE_ABI="cp399", CHAOTIC_EINK_OFFLINE="1", CHAOTIC_EINK_PRIVATE_PYTHON=PYTHON):
                # cp399 has no vendored wheels: the fetch goes to the unroutable mirror, which the
                # network guard refuses (and never anywhere else)
                with hermetic.expect_blocked() as blocked:
                    result = runtime.ensure_runtime("daemon", index=PackageIndex(UNROUTABLE))
                self.assertTrue(all("192.0.2.1" in what for what in blocked), blocked)
                self.assertEqual(result.python, PYTHON)
                self.assertEqual(result.abi, "cp%d%d" % sys.version_info[:2])
                self.assertIn("running_on_private_python", health.attention_codes())
                self.assertTrue(list(paths.runtime_dir().glob("failed-cp399-*")))
                # the app role never takes the private rung
                with self.assertRaises(runtime.RuntimeUnavailable):
                    runtime.ensure_runtime("app")

    def test_two_concurrent_launches_build_once(self):
        with ScratchHome(copy_install=True) as home:
            code = "from chaotic_eink import runtime; print(runtime.ensure_runtime('app').site)"
            environment = {**os.environ, "PYTHONPATH": str(home.path("share/app")), "CHAOTIC_EINK_OFFLINE": "1"}
            procs = [subprocess.Popen([PYTHON, "-B", "-S", "-P", "-c", code], env=environment, cwd="/",
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
            outputs = [p.communicate(timeout=180) for p in procs]
            sites = {out.strip() for out, _err in outputs}
            self.assertEqual(len(sites), 1, outputs)
            builds = home.path("state/heal.log").read_text().count("build: probe ok")
            self.assertEqual(builds, 1)

    def test_gc_removes_stale_tmp_and_keeps_current(self):
        with ScratchHome(copy_install=True):
            abi = "cp%d%d" % sys.version_info[:2]
            site = runtime.ensure_system_site(PYTHON, abi, index=PackageIndex(UNROUTABLE)).site
            stale = paths.runtime_dir() / ".tmp-cp314-999999-half"
            (stale / "PIL").mkdir(parents=True)
            removed = runtime.gc_sites()
            self.assertIn(stale.name, removed)
            self.assertTrue(site.exists())

    def test_os_update_forces_a_full_probe(self):
        with ScratchHome(copy_install=True) as home:
            release = home.path("os-release")
            release.write_text('BUILD_ID="20261101"\nVERSION_ID="3.8"\n')
            with env(CHAOTIC_EINK_OS_RELEASE=str(release), CHAOTIC_EINK_OFFLINE="1"):
                first = runtime.ensure_runtime("app")
                release.write_text('BUILD_ID="20261201"\nVERSION_ID="3.9"\n')
                second = runtime.ensure_runtime("app")
            self.assertTrue(second.built, "slow path with a full probe after an OS change")
            self.assertEqual(first.site, second.site)
            self.assertIn("SteamOS / Python update detected", home.path("state/heal.log").read_text())


@needs_site
class Launcher(unittest.TestCase):
    def run_wrapper(self, home: Path, name: str, *argv, extra=None):
        environment = {k: v for k, v in os.environ.items() if not k.startswith("CHAOTIC_EINK")}
        environment.update(LD_PRELOAD="/nonexistent/libbroken.so", LD_LIBRARY_PATH="/nonexistent",
                           PYTHONPATH="/nonexistent/site-packages", PYTHONHOME="/nonexistent",
                           CHAOTIC_EINK_OFFLINE="1", **(extra or {}))
        return subprocess.run([str(home / "bin" / name), *argv], env=environment, capture_output=True, text=True,
                              timeout=120, cwd="/")

    def test_wrapper_survives_polluted_environment_and_sys_path_is_clean(self):
        with ScratchHome(copy_install=True) as home:
            proc = self.run_wrapper(home.root, "chaotic-eink", "version")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("installed", proc.stdout)
            code = ("import sys,json; print(json.dumps(sys.path))")
            out = subprocess.run([PYTHON, "-B", "-S", "-P", "-c", code], capture_output=True, text=True,
                                 env={"PYTHONPATH": str(home.path("share/app"))}, cwd="/").stdout
            entries = json.loads(out)
            self.assertFalse([e for e in entries if "site-packages" in e])
            self.assertFalse([e for e in entries if e.endswith("chaotic_eink")])

    def test_daemon_role_heals_deleted_wrappers_and_execs_on_the_site(self):
        with ScratchHome(copy_install=True) as home:
            for wrapper in home.path("bin").glob("chaotic-eink*"):
                wrapper.unlink()
            environment = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "CHAOTIC_EINK_HOME": str(home.root),
                           "CHAOTIC_EINK_OFFLINE": "1", "CHAOTIC_EINK_LAUNCHER_PRINT": "1",
                           "PYTHONPATH": str(home.path("share/app"))}
            proc = subprocess.run([PYTHON, "-B", "-S", "-P", "-m", "chaotic_eink.launcher", "daemon"], env=environment,
                                  capture_output=True, text=True, timeout=180, cwd="/")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("-m chaotic_eink.daemon", proc.stdout)
            self.assertEqual(sorted(p.name for p in home.path("bin").glob("chaotic-eink*")),
                             ["chaotic-eink", "chaotic-eink-app", "chaotic-eink-daemon", "chaotic-eink-mcp"])

    def test_dry_run_refuses_the_real_config_dir(self):
        environment = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "CHAOTIC_EINK_DRY_RUN": "1",
                       "PYTHONPATH": str(REPO)}
        proc = subprocess.run([PYTHON, "-B", "-S", "-P", "-m", "chaotic_eink.launcher", "daemon"], env=environment,
                              capture_output=True, text=True, timeout=60, cwd="/")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("CHAOTIC_EINK_HOME", proc.stderr)

    def test_nothing_written_into_the_repo_or_app_upstream(self):
        before = sorted(str(p) for p in (BASE / "share/app/upstream").rglob("*"))
        with ScratchHome(copy_install=True):
            runtime.ensure_runtime("app")
        after = sorted(str(p) for p in (BASE / "share/app/upstream").rglob("*"))
        self.assertEqual(before, after)
        self.assertFalse((REPO / "upstream/py_modules").exists())
