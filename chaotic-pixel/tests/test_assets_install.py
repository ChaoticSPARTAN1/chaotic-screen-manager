# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Asset pipeline (incl. ffmpeg isolation fallbacks), folder browser, installer and launcher in a scratch HOME."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import unittest
from pathlib import Path

from tests import _util
from chaotic_pixel import installer
from chaotic_pixel.core import fsbrowse
from chaotic_pixel.core.assets import AssetStore
from chaotic_pixel.core.registry import OpError
from chaotic_pixel.core.spawn import FakeRunner, Result, Runner
from chaotic_pixel.gfx.canvas import Canvas
from chaotic_pixel.gfx.gif import decode_gif
from chaotic_pixel.gfx.png import encode_png
from chaotic_pixel.paths import Paths


class NoSystemdRun(Runner):
    """Runner with systemd-run hidden: exercises the RLIMIT_AS fallback."""

    def which(self, name):
        return None if name == "systemd-run" else shutil.which(name)


class NoTools(Runner):
    def which(self, name):
        return None


class AssetTests(unittest.TestCase):
    def setUp(self):
        self._env = _util.scratch_env()
        self.tmp = self._env.__enter__()
        self.paths = Paths.from_env().ensure()
        self.src = self.tmp / "src"
        self.src.mkdir()
        c = Canvas(128, 108)
        c.rect(0, 0, 64, 54, (200, 0, 0))
        c.rect(64, 54, 64, 54, (0, 0, 200))
        (self.src / "big.png").write_bytes(encode_png(c))

    def tearDown(self):
        self._env.__exit__(None, None, None)

    def test_png_in_process_without_any_tool(self):
        store = AssetStore(self.paths, NoTools())
        res = store.import_file(str(self.src / "big.png"))
        self.assertEqual(res["name"], "big")
        content = store.load_content("big")
        self.assertEqual((content.frames[0].w, content.frames[0].h), (64, 54))
        self.assertEqual(content.frames[0].get(0, 0), (200, 0, 0))

    def test_errors_without_tools(self):
        (self.src / "x.jpg").write_bytes(b"\xff\xd8\xff\xe0 not really")
        with self.assertRaises(OpError) as ctx:
            AssetStore(self.paths, NoTools()).import_file(str(self.src / "x.jpg"))
        self.assertEqual(ctx.exception.error, "tool_missing")
        with self.assertRaises(OpError):
            AssetStore(self.paths, NoTools()).import_file("relative.png")
        with self.assertRaises(OpError):
            AssetStore(self.paths, NoTools()).import_file(str(self.src / "big.png"), name="bad name!")

    @unittest.skipUnless(_util.have("ffmpeg"), "ffmpeg missing")
    def test_animation_via_ffmpeg_rlimit_fallback(self):
        anim = self.src / "anim.gif"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
                        "-t", "2", str(anim)], check=True, timeout=60)
        store = AssetStore(self.paths, NoSystemdRun())
        res = store.import_file(str(anim), fit="contain", fps=5)
        self.assertGreater(res["frames"], 1)
        self.assertIn("rlimit", " ".join(res["notes"]))
        dec = decode_gif(store._gif(res["name"]).read_bytes())
        self.assertEqual((dec.width, dec.height), (64, 54))
        self.assertLessEqual(store._gif(res["name"]).stat().st_size, 32768)

    @unittest.skipUnless(_util.have("ffmpeg") and _util.have("systemd-run") and _util.user_manager_reachable(),
                         "ffmpeg/systemd-run missing, or no user manager (hermetic run)")
    def test_jpg_through_isolated_unit(self):
        jpg = self.src / "photo.jpg"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240",
                        "-frames:v", "1", str(jpg)], check=True, timeout=60)
        res = AssetStore(self.paths, Runner()).import_file(str(jpg))
        self.assertEqual(res["frames"], 1)
        self.assertTrue(any("systemd-run" in n or "rlimit" in n for n in res["notes"]))

    @unittest.skipUnless(_util.have("rsvg-convert"), "rsvg-convert missing")
    def test_svg(self):
        svg = self.src / "i.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="5" '
                       'fill="#0f0"/></svg>')
        res = AssetStore(self.paths, NoSystemdRun()).import_file(str(svg))
        self.assertEqual(res["frames"], 1)

    def test_upload_temp_consumed(self):
        store = AssetStore(self.paths, NoTools())
        up = store.new_upload_path("big.png")
        shutil.copy(self.src / "big.png", up)
        store.import_file(str(up), consume=True)
        self.assertFalse(up.exists())

    def test_thumbnail_hang_is_bounded(self):
        runner = FakeRunner(tools={"ffmpeg": "/usr/bin/ffmpeg"})
        from chaotic_pixel.core.spawn import Result
        runner.script[("/usr/bin/ffmpeg",)] = Result(124, b"", b"", timed_out=True)
        (self.src / "slow.webp").write_bytes(b"RIFF....WEBP")
        t = time.time()
        self.assertIsNone(AssetStore(self.paths, runner).thumbnail(str(self.src / "slow.webp")))
        self.assertLess(time.time() - t, 1)
        self.assertEqual(len(runner.calls), 1)

    def test_fs_browse_rules(self):
        home = Path(os.environ["HOME"])
        (home / "Pictures").mkdir()
        (home / "Pictures/a.gif").write_bytes(b"GIF89a")
        (home / "Pictures/b.webp").write_bytes(b"x")
        (home / "Pictures/notes.txt").write_text("x")
        r = fsbrowse.browse(str(home / "Pictures"), home)
        names = {f["name"]: f["importable"] for f in r["files"]}
        self.assertEqual(names, {"a.gif": True, "b.webp": False})
        with self.assertRaises(OpError):
            fsbrowse.browse("/etc", home)
        self.assertTrue(fsbrowse.browse("/etc", home, confirm=True)["dirs"])
        self.assertIn("Pictures", [q["label"] for q in r["roots"]])


class InstallTests(unittest.TestCase):
    def setUp(self):
        self._env = _util.scratch_env()
        self.tmp = self._env.__enter__()
        os.environ.pop("CHAOTIC_PIXEL_HOME")
        for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
            os.environ.pop(k, None)
        self.home = Path(os.environ["HOME"])
        self.paths = Paths.from_env()

    def tearDown(self):
        self._env.__exit__(None, None, None)

    def test_scratch_install_layout_and_launcher(self):
        res = installer.install(self.paths, FakeRunner())
        expected = [".local/bin/chaotic-pixel", ".local/bin/chaotic-pixel-app", ".local/bin/chaotic-pixel-bootstrap-python",
                    ".config/systemd/user/chaotic-pixel.service", ".local/share/applications/chaotic-pixel.desktop",
                    ".local/share/icons/hicolor/scalable/apps/chaotic-pixel.svg",
                    ".local/share/chaotic-pixel/app/current/src/main.py"]
        for rel in expected:
            self.assertTrue((self.home / rel).exists(), rel)
        self.assertFalse(res["enabled"])
        for f in self.home.rglob("*"):
            self.assertNotIn(f.name, ("owner.json", "takeover.marker"))
        launcher = str(self.home / ".local/bin/chaotic-pixel")
        polluted = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LD_PRELOAD": "/nonexistent/libx.so",
                    "LD_LIBRARY_PATH": "/nonexistent", "XDG_RUNTIME_DIR": str(self.tmp / "run")}
        os.makedirs(polluted["XDG_RUNTIME_DIR"])
        for env in (polluted, {"HOME": str(self.home)}, {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}):
            p = subprocess.run(["/bin/sh", launcher, "version"], capture_output=True, env=env, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr.decode())
            self.assertIn('"version"', p.stdout.decode())
        self.assertEqual(installer.install(self.paths, FakeRunner())["installed"], res["installed"])

    @unittest.skipUnless(_util.have("systemd-analyze"), "systemd-analyze missing")
    def test_unit_verifies(self):
        installer.install(self.paths, FakeRunner())
        unit = self.home / ".config/systemd/user/chaotic-pixel.service"
        p = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)], capture_output=True, text=True, timeout=60)
        bad = [l for l in (p.stdout + p.stderr).splitlines() if "chaotic-pixel.service" in l and "Unknown" in l]
        self.assertEqual(bad, [], p.stdout + p.stderr)

    def test_launcher_interpreter_cache_and_broken(self):
        installer.install(self.paths, FakeRunner())
        launcher = str(self.home / ".local/bin/chaotic-pixel")
        run = self.tmp / "run"
        run.mkdir()
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": str(run)}
        subprocess.run(["/bin/sh", launcher, "version"], capture_output=True, env=env, timeout=60, check=True)
        cache = run / "chaotic-pixel/python"
        self.assertEqual(cache.read_text().splitlines()[0], "/usr/bin/python3")
        cache.write_text("/nonexistent/python3\nstale:key\n")                       # path gone
        subprocess.run(["/bin/sh", launcher, "version"], capture_output=True, env=env, timeout=60, check=True)
        self.assertEqual(cache.read_text().splitlines()[0], "/usr/bin/python3")
        state = self.home / ".local/state/chaotic-pixel"
        (state / "last-start-failed").write_text("x")                                 # stamp drops the cache
        subprocess.run(["/bin/sh", launcher, "version"], capture_output=True, env=env, timeout=60, check=True)
        self.assertFalse((state / "last-start-failed").exists())
        # all interpreters hidden: exit 78, BROKEN written, bootstrap started once (no systemd-run here)
        bad = dict(env, CHAOTIC_PIXEL_PYTHON="/nonexistent")
        fake_bin = self.tmp / "fakebin"
        fake_bin.mkdir()
        boot = self.home / ".local/bin/chaotic-pixel-bootstrap-python"
        boot.write_text(f"#!/bin/sh\ntouch {self.tmp}/bootstrap-ran\n")
        script = Path(launcher).read_text().replace("/usr/bin/python3", "/nonexistent/python3") \
            .replace("/usr/bin/systemd-run", "/nonexistent/systemd-run")
        hidden = self.tmp / "launcher-hidden.sh"
        hidden.write_text(script)
        cache.unlink()
        p = subprocess.run(["/bin/sh", str(hidden), "daemon"], capture_output=True, env=bad, timeout=60)
        self.assertEqual(p.returncode, 78)
        self.assertTrue((state / "BROKEN").exists())
        time.sleep(0.5)
        self.assertTrue((self.tmp / "bootstrap-ran").exists())
        self.assertEqual((state / "start-failures").read_text().strip(), "1")
        # a working interpreter again: the launcher clears the BROKEN marker itself
        subprocess.run(["/bin/sh", launcher, "version"], capture_output=True, env=env, timeout=60, check=True)
        self.assertFalse((state / "BROKEN").exists())

    def test_unit_documentation_points_at_installed_copy(self):
        installer.install(self.paths, FakeRunner())
        unit = (self.home / ".config/systemd/user/chaotic-pixel.service").read_text()
        doc = next(l for l in unit.splitlines() if l.startswith("Documentation="))
        target = Path(doc.split("file://", 1)[1])
        self.assertEqual(target, self.home / ".local/share/chaotic-pixel/app/current/README.md")
        self.assertTrue(target.exists())

    def test_installer_runtime_step(self):
        from chaotic_pixel.core import doctor
        # offline (CHAOTIC_PIXEL_NO_NETWORK in the scratch env): system Python, doctor warns
        res = installer.install(self.paths, FakeRunner())
        self.assertFalse(res["runtime"]["installed"])
        self.assertIn("network disabled", res["runtime"]["note"])
        rep = doctor.run(self.paths, FakeRunner(), full=False, write=False)
        row = next(c for c in rep["checks"] if c["id"] == "private_runtime")
        self.assertEqual((row["level"], row["state"]), ("warning", "missing"))
        # opt-out
        self.assertEqual(installer.install(self.paths, FakeRunner(), runtime=False)["runtime"],
                         {"skipped": "--no-runtime"})
        # default with a (local, hash-pinned) tarball: the real bootstrap script runs and stamps the version
        tar_dir = self.tmp / "t"
        (tar_dir / "python/bin").mkdir(parents=True)
        os.symlink("/usr/bin/python3", tar_dir / "python/bin/python3")
        tarball = self.tmp / "py.tar.gz"
        subprocess.run(["tar", "-czf", str(tarball), "-C", str(tar_dir), "python"], check=True)
        import hashlib
        sha = hashlib.sha256(tarball.read_bytes()).hexdigest()
        real_lock = (_util.ROOT / "install/python-runtime.lock").read_text()
        lock = self.tmp / "test.lock"
        lock.write_text(real_lock.replace(doctor.runtime_lock(self.paths)["SHA256"], sha))
        os.environ.update(CHAOTIC_PIXEL_RUNTIME_TARBALL=str(tarball), CHAOTIC_PIXEL_RUNTIME_LOCK=str(lock))
        from chaotic_pixel.core.spawn import Runner
        dry = installer.install(self.paths, Runner(), dry_run=True)
        self.assertIn("would_run", dry["runtime"])
        res = installer.install(self.paths, Runner())
        self.assertTrue(res["runtime"]["installed"], res["runtime"])
        self.assertEqual(doctor.private_runtime_state(self.paths)["state"], "ok")
        again = installer.install(self.paths, Runner())
        self.assertIn("already", again["runtime"]["note"])
        # the launcher now prefers the private runtime
        launcher = str(self.home / ".local/bin/chaotic-pixel")
        run = self.tmp / "run2"
        run.mkdir()
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": str(run)}
        subprocess.run(["/bin/sh", launcher, "version"], capture_output=True, env=env, timeout=60, check=True)
        self.assertEqual((run / "chaotic-pixel/python").read_text().splitlines()[0],
                         str(self.home / ".local/share/chaotic-pixel/runtime/python/bin/python3"))

    def test_bootstrap_from_local_tarball_checks_hash(self):
        tar_dir = self.tmp / "t"
        (tar_dir / "python/bin").mkdir(parents=True)
        os.symlink("/usr/bin/python3", tar_dir / "python/bin/python3")
        tarball = self.tmp / "py.tar.gz"
        subprocess.run(["tar", "-czf", str(tarball), "-C", str(tar_dir), "python"], check=True)
        import hashlib
        sha = hashlib.sha256(tarball.read_bytes()).hexdigest()
        script = str(_util.ROOT / "install/bootstrap-python.sh")
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "CHAOTIC_PIXEL_RUNTIME_TARBALL": str(tarball),
               "CHAOTIC_PIXEL_RUNTIME_LOCK": str(_util.ROOT / "install/python-runtime.lock")}
        p = subprocess.run(["/bin/sh", script], capture_output=True, env=env, timeout=60)
        self.assertNotEqual(p.returncode, 0, "the pinned hash must not match a fake tarball")
        p = subprocess.run(["/bin/sh", script], capture_output=True, env=dict(env, CHAOTIC_PIXEL_RUNTIME_SHA256=sha),
                           timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertTrue((self.home / ".local/share/chaotic-pixel/runtime/python/bin/python3").exists())

    def _fake_systemctl(self):
        """A systemctl first on PATH that only logs its argv: proves which calls would have gone out."""
        fake = _util.mkdtemp(self, "cp-fakebin-")
        log = fake / "systemctl.log"
        script = fake / "systemctl"
        script.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit 0\n')
        script.chmod(0o755)
        return fake, log

    def _install_sh(self, fake, *args):
        prefix = _util.mkdtemp(self, "cp-prefix-")
        env = dict(os.environ, PATH=f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}", CHAOTIC_PIXEL_NO_NETWORK="1")
        env.pop("CHAOTIC_PIXEL_HOME", None)
        p = subprocess.run(["/bin/sh", str(_util.ROOT / "install.sh"), "--prefix", str(prefix), *args],
                           capture_output=True, text=True, env=env, timeout=120)
        return p, prefix

    def test_install_sh_prefix_enable_never_runs_real_systemctl(self):
        fake, log = self._fake_systemctl()
        p, prefix = self._install_sh(fake, "--enable", "--no-runtime")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(log.exists(), f"systemctl was called: {log.read_text() if log.exists() else ''}")
        self.assertIn("enable_refused", p.stdout)
        self.assertIn("non-default prefix", p.stdout)
        self.assertIn('"enabled": false', p.stdout)
        self.assertTrue((prefix / ".config/systemd/user/chaotic-pixel.service").exists(), "the install itself ran")
        dry, _ = self._install_sh(fake, "--enable", "--no-runtime", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("unit NOT enabled: non-default prefix", dry.stdout)
        self.assertFalse(log.exists())

    def test_install_sh_allow_real_systemd_override(self):
        """The explicit override reaches systemctl (the fake one on PATH here, never the real one)."""
        fake, log = self._fake_systemctl()
        p, _ = self._install_sh(fake, "--enable", "--no-runtime", "--allow-real-systemd")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(log.read_text().splitlines(),
                         ["--user daemon-reload", "--user enable chaotic-pixel.service",
                          "--user restart chaotic-pixel.service"])

    def test_failed_service_update_stops_install_and_can_be_retried(self):
        unit = "chaotic-pixel.service"
        commands = [("systemctl", "--user", "daemon-reload"),
                    ("systemctl", "--user", "enable", unit), ("systemctl", "--user", "restart", unit)]
        for index, command in enumerate(commands):
            with self.subTest(command=command):
                runner = FakeRunner(script={command: Result(1, stderr=b"service error")})
                with self.assertRaises(OpError) as caught:
                    installer.install(self.paths, runner, enable=True, allow_real_systemd=True, runtime=False)
                self.assertEqual(caught.exception.error, "service_update_failed")
                self.assertEqual([tuple(c) for c in runner.calls if c[0] == "systemctl"], commands[:index+1])
        runner = FakeRunner()
        self.assertTrue(installer.install(self.paths, runner, enable=True, allow_real_systemd=True,
                                          runtime=False)["enabled"])
        self.assertEqual([tuple(c) for c in runner.calls if c[0] == "systemctl"], commands)

    def test_systemd_guard_on_rollback_uninstall_and_dev(self):
        runner = FakeRunner()
        self.assertIn("non-default prefix", installer.real_systemd_refusal(self.paths))
        res = installer.install(self.paths, runner, enable=True)
        self.assertFalse(res["enabled"])
        self.assertIn("enable_refused", res)
        out = installer.uninstall(self.paths, runner)
        self.assertIn("systemd_refused", out)
        self.assertEqual([c for c in runner.calls if c and c[0] == "systemctl"], [])
        os.environ["CHAOTIC_PIXEL_HOME"] = str(self.tmp / "dev")
        try:
            self.assertIn("dev instance", installer.real_systemd_refusal(Paths.from_env()))
        finally:
            os.environ.pop("CHAOTIC_PIXEL_HOME")
        installer.install(self.paths, runner, enable=True, allow_real_systemd=True)
        self.assertIn(["systemctl", "--user", "restart", "chaotic-pixel.service"], runner.calls)

    def test_uninstall_guards_and_rollback(self):
        installer.install(self.paths, FakeRunner())
        with self.assertRaises(OpError):
            installer.uninstall(self.paths, FakeRunner(), owner="chaotic")
        with self.assertRaises(OpError):
            installer.uninstall(self.paths, FakeRunner(), registrations_present=True)
        with self.assertRaises(OpError):
            installer.rollback(self.paths, FakeRunner())
        dry = installer.uninstall(self.paths, FakeRunner(), dry_run=True)
        self.assertTrue(dry["remove"])
        installer.uninstall(self.paths, FakeRunner())
        self.assertFalse((self.home / ".local/bin/chaotic-pixel").exists())


