# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""handoff (fake systemctl), stock_viable, doctor --fix and retire-stock on scratch prefixes."""
from __future__ import annotations

import contextlib
import http.server
import json
import os
import shutil
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

from chaotic_eink import doctor, handoff, paths, runtime, templating

from ._support import BASE, PYTHON, REPO, ScratchHome, env, free_port, needs_site, write_exe

FAKE_SYSTEMCTL = r'''#!/usr/bin/env python3
import json, os, sys
state_path = os.environ["FAKE_SYSTEMD_STATE"]
state = json.load(open(state_path))
args = [a for a in sys.argv[1:] if a != "--user"]
open(state_path + ".log", "a").write(" ".join(args) + "\n")
flag = os.environ.get("FAKE_FLAG_PATH", "")
units = state["units"]
def unit(name):
    return units.setdefault(name.replace(".service", ""), {"LoadState": "not-found", "ActiveState": "inactive"})
cmd = args[0]
if cmd == "show":
    u = unit(args[1])
    for prop in args[2:]:
        key = prop[2:]
        print(f"{key}={u.get(key, '')}")
elif cmd in ("start", "restart"):
    u = unit(args[-1])
    u["ActiveState"] = "active"
    u["flag_at_start"] = os.path.exists(flag)
elif cmd == "enable":
    u = unit(args[-1]); u["ActiveState"] = "active"; u["UnitFileState"] = "enabled"
    u["flag_at_start"] = os.path.exists(flag)
elif cmd == "stop":
    u = unit(args[-1]); u["ActiveState"] = "inactive"
    u["flag_at_stop"] = os.path.exists(flag)
elif cmd == "is-active":
    print(unit(args[-1]).get("ActiveState", "inactive"))
json.dump(state, open(state_path, "w"))
'''


class FakeHealth(http.server.BaseHTTPRequestHandler):
    """Answers /v1/health (stock) and /v1/chaotic/health from the fake systemd state."""
    state_path = ""
    behaviour: dict = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        units = json.load(open(self.state_path))["units"]
        which = "chaotic-eink-daemon" if "chaotic" in self.path else "jsaux-eink-daemon"
        active = units.get(which, {}).get("ActiveState") == "active"
        if which == "jsaux-eink-daemon" and self.behaviour.get("stock_always_up"):
            active = True
        healthy = active and self.behaviour.get(f"{which}_healthy", True)
        if not active:
            self.send_response(503)
            self.end_headers()
            return
        body = json.dumps({"ready": healthy, "connected": healthy and self.behaviour.get("connects", True)}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeSystem:
    def __init__(self, home: ScratchHome, *, stock_loaded=True, stock_files=True, abi_natives=True):
        self.home = home
        self.dir = home.path("fake")
        self.dir.mkdir()
        stock = home.path("homebrew/plugins/jsaux-eink-display")
        if stock_files:
            (stock / "py_modules/PIL").mkdir(parents=True)
            (stock / "eink_daemon.py").write_text("# fake stock daemon\n")
            if abi_natives:
                abi = "cp%d%d" % sys.version_info[:2]
                (stock / f"py_modules/PIL/_imaging.cpython-{abi[2:]}-x86_64-linux-gnu.so").write_bytes(b"")
        units = {"jsaux-eink-daemon": {
            "LoadState": "loaded" if stock_loaded else "not-found", "ActiveState": "active",
            "ExecStart": f"{{ path=/usr/bin/env ; argv[]=/usr/bin/env python3 {stock}/eink_daemon.py --port 39062 ; }}",
            "WorkingDirectory": str(stock)}}
        self.state = self.dir / "state.json"
        self.state.write_text(json.dumps({"units": units}))
        write_exe(self.dir / "bin/systemctl", FAKE_SYSTEMCTL)
        self.port = free_port()
        FakeHealth.state_path = str(self.state)
        FakeHealth.behaviour = {}
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), FakeHealth)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        (paths.systemd_user_dir()).mkdir(parents=True, exist_ok=True)
        (paths.systemd_user_dir() / paths.SERVICE_UNIT).write_text("[Unit]\n")
        self._env = env(PATH=f"{self.dir / 'bin'}:/usr/bin:/bin", FAKE_SYSTEMD_STATE=str(self.state),
                        FAKE_FLAG_PATH=str(paths.owner_flag()), CHAOTIC_EINK_PORT=str(self.port),
                        CHAOTIC_EINK_STOCK_HEALTH_URL=f"http://127.0.0.1:{self.port}/v1/health",
                        JSAUX_SHARED_BLE_ADAPTER_LOCK=str(self.dir / "ble.lock"),
                        JSAUX_SHARED_BLE_FOREGROUND_PRIORITY=str(self.dir / "prio.json"),
                        CHAOTIC_EINK_STOCK_PYTHON=str(write_exe(self.dir / "bin/stockpy", "#!/bin/sh\nexit 0\n")))
        self._env.__enter__()
        self._runtime = runtime.ensure_runtime
        runtime.ensure_runtime = lambda role, **kw: None

    def close(self):
        runtime.ensure_runtime = self._runtime
        self._env.__exit__(None, None, None)
        self.server.shutdown()
        self.server.server_close()

    def units(self) -> dict:
        return json.loads(self.state.read_text())["units"]

    def calls(self) -> list[str]:
        log = Path(str(self.state) + ".log")
        return log.read_text().splitlines() if log.exists() else []


NOSLEEP = lambda s: time.sleep(min(s, 0.05))  # noqa: E731


class StockViable(unittest.TestCase):
    def test_cases(self):
        with ScratchHome() as home:
            fake = FakeSystem(home)
            try:
                self.assertEqual(handoff.stock_viable(), (True, "ok"))
                self.assertEqual(handoff.stock_viable(abi="cp399"), (False, "no natives for cp399"))
                with env(CHAOTIC_EINK_STOCK_PYTHON=str(write_exe(fake.dir / "bin/badpy",
                                                                 "#!/bin/sh\necho 'ImportError: boom' >&2\nexit 1\n"))):
                    ok, reason = handoff.stock_viable()
                    self.assertFalse(ok)
                    self.assertTrue(reason.startswith("import probe failed: ImportError: boom"), reason)
            finally:
                fake.close()

    def test_missing_files_and_not_loaded(self):
        with ScratchHome() as home:
            fake = FakeSystem(home, stock_files=False)
            try:
                self.assertEqual(handoff.stock_viable(), (False, "missing files"))
            finally:
                fake.close()
        with ScratchHome() as home:
            fake = FakeSystem(home, stock_loaded=False)
            try:
                self.assertFalse(handoff.stock_viable()[0])
            finally:
                fake.close()


class Handoff(unittest.TestCase):
    def test_rerun_when_already_chaotic_is_a_no_op(self):
        """Installer test 2026-11-15: re-running setup waited on our own daemon's Bluetooth lease."""
        from unittest import mock
        with ScratchHome() as home:
            fake = FakeSystem(home)
            try:
                def no_lease():
                    raise AssertionError("must not take the Bluetooth lease when nothing changes")
                with mock.patch.object(handoff, "already_chaotic", return_value=True), \
                        mock.patch.object(handoff, "ble_lease", no_lease):
                    result = handoff.handoff_chaotic(sleep=NOSLEEP)
                self.assertEqual((result["ok"], result["changed"]), (True, False))
            finally:
                fake.close()

    def test_chaotic_success_order_dropin_and_settings_import(self):
        with ScratchHome() as home:
            fake = FakeSystem(home)
            stock_settings = paths.stock_settings_dir()
            stock_settings.mkdir(parents=True)
            (stock_settings / "settings.json").write_text(json.dumps({
                "device_address": "AA:BB", "agent_token": "secret",
                "custom_selected_path": f"{stock_settings}/custom-assets/x.png"}))
            (stock_settings / "custom-assets").mkdir()
            (stock_settings / "custom-assets/x.png").write_bytes(b"png")
            try:
                result = handoff.handoff_chaotic(sleep=NOSLEEP)
                self.assertTrue(result["ok"])
                units = fake.units()
                self.assertTrue(units["jsaux-eink-daemon"]["flag_at_stop"], "flag created before the stock stop")
                self.assertEqual(units["chaotic-eink-daemon"]["ActiveState"], "active")
                self.assertTrue(templating.dropin_path().exists())
                self.assertIn("!" + str(paths.owner_flag()), templating.dropin_path().read_text())
                imported = json.loads((paths.config_dir() / "settings.json").read_text())
                self.assertNotIn("agent_token", imported)
                self.assertEqual(imported["custom_selected_path"], f"{paths.config_dir()}/custom-assets/x.png")
                calls = fake.calls()
                self.assertLess(calls.index("stop jsaux-eink-daemon.service"), calls.index("enable --now chaotic-eink-daemon.service"))
            finally:
                fake.close()

    def test_abort_when_stock_keeps_answering(self):
        with ScratchHome() as home:
            fake = FakeSystem(home)
            FakeHealth.behaviour["stock_always_up"] = True
            try:
                with self.assertRaises(handoff.HandoffError):
                    handoff.handoff_chaotic(sleep=NOSLEEP)
                self.assertFalse(paths.owner_flag().exists(), "flag removed on abort")
            finally:
                fake.close()

    def test_rollback_when_both_fail_leaves_chaotic_in_charge(self):
        with ScratchHome() as home:
            fake = FakeSystem(home)
            FakeHealth.behaviour.update({"chaotic-eink-daemon_healthy": False, "jsaux-eink-daemon_healthy": False})
            try:
                with self.assertRaises(handoff.HandoffError) as caught:
                    original = handoff.poll
                    handoff.poll = lambda fn, timeout, interval=1.0, sleep=None: original(fn, 0.5, 0.05)
                    try:
                        handoff.handoff_chaotic(sleep=NOSLEEP)
                    finally:
                        handoff.poll = original
                self.assertIn("Neither app came up cleanly", str(caught.exception))
                self.assertTrue(paths.owner_flag().exists(), "flag re-created")
                units = fake.units()
                self.assertEqual(units["chaotic-eink-daemon"]["ActiveState"], "active")
                self.assertEqual(units["jsaux-eink-daemon"]["ActiveState"], "inactive")
            finally:
                fake.close()

    def test_rollback_to_viable_stock(self):
        with ScratchHome() as home:
            fake = FakeSystem(home)
            FakeHealth.behaviour.update({"chaotic-eink-daemon_healthy": False})
            original = handoff.poll
            handoff.poll = lambda fn, timeout, interval=1.0, sleep=None: original(fn, 0.5, 0.05)
            try:
                with self.assertRaises(handoff.HandoffError) as caught:
                    handoff.handoff_chaotic(sleep=NOSLEEP)
                self.assertIn("rolled back to stock", str(caught.exception))
                self.assertFalse(paths.owner_flag().exists())
            finally:
                handoff.poll = original
                fake.close()

    def test_stock_refuses_when_not_viable(self):
        with ScratchHome() as home:
            fake = FakeSystem(home, stock_files=False)
            try:
                with self.assertRaises(handoff.HandoffError) as caught:
                    handoff.handoff_stock(sleep=NOSLEEP)
                self.assertIn("missing files", str(caught.exception))
            finally:
                fake.close()

    def test_handoff_stock_restarts_chaotic_when_stock_fails(self):
        with ScratchHome() as home:
            fake = FakeSystem(home)
            handoff.create_flag()
            FakeHealth.behaviour.update({"jsaux-eink-daemon_healthy": False})
            original = handoff.poll
            handoff.poll = lambda fn, timeout, interval=1.0, sleep=None: original(fn, 0.5, 0.05)
            try:
                with self.assertRaises(handoff.HandoffError):
                    handoff.handoff_stock(sleep=NOSLEEP)
                self.assertTrue(paths.owner_flag().exists())
                self.assertEqual(fake.units()["chaotic-eink-daemon"]["ActiveState"], "active")
            finally:
                handoff.poll = original
                fake.close()

    def test_foreground_token_is_waited_out_never_rewritten(self):
        with ScratchHome() as home:
            fake = FakeSystem(home)
            try:
                token = {"source": "jsaux-eink-desktop", "pid": os.getpid(), "expires_at": time.time() + 2}
                handoff.priority_path().write_text(json.dumps(token))
                messages = []
                outcome = handoff.wait_foreground_token(messages.append, sleep=lambda s: time.sleep(min(s, 0.5)))
                self.assertEqual(outcome, "waited")
                self.assertTrue(any("close it" in m for m in messages))
                self.assertEqual(json.loads(handoff.priority_path().read_text()), token)
                token["pid"] = 999999
                handoff.priority_path().write_text(json.dumps({**token, "expires_at": time.time() + 100}))
                self.assertEqual(handoff.wait_foreground_token(messages.append), "owner gone")
            finally:
                fake.close()


@needs_site
@contextlib.contextmanager
def dead_health_ports():
    """Point both health probes at a loopback port this process holds bound but not listening:
    the probe is refused at once, and the kernel can never hand that port out as the probe's own
    source port (a free default port in the ephemeral range can self-connect and read the request
    back as its reply)."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
        with env(CHAOTIC_EINK_PORT=str(port), CHAOTIC_EINK_STOCK_HEALTH_URL=f"http://127.0.0.1:{port}/v1/health"):
            yield port


class HttpProbe(unittest.TestCase):
    def test_a_garbled_reply_is_not_an_answer(self):
        """A peer that echoes the request back (what a TCP self-connect looks like) or answers
        with junk reads as "not answering", never as an exception out of doctor/status."""
        for reply in (b"GET /v1/health HTTP/1.1\r\n\r\n", b"\x00\x01junk\r\n\r\n"):
            with self.subTest(reply=reply), socket.create_server(("127.0.0.1", 0)) as server:
                def answer():
                    conn, _ = server.accept()
                    with conn:
                        conn.recv(65536)
                        conn.sendall(reply)
                thread = threading.Thread(target=answer, daemon=True)
                thread.start()
                self.assertIsNone(handoff._http_ok(f"http://127.0.0.1:{server.getsockname()[1]}/v1/health"))
                thread.join(5)

    def test_a_dead_port_is_not_an_answer(self):
        with dead_health_ports() as port:
            self.assertIsNone(handoff._http_ok(f"http://127.0.0.1:{port}/v1/health"))
            self.assertFalse(handoff.stock_answering())


class Doctor(unittest.TestCase):
    def test_fix_restores_damaged_install_without_the_repo(self):
        with ScratchHome(copy_install=True) as home:
            from ._support import install_scratch
            install_scratch(home.root, units=True)
            unit = paths.systemd_user_dir() / paths.SERVICE_UNIT
            wrapper = paths.wrapper_path("chaotic-eink-mcp")
            font = paths.fonts_dir() / "DejaVuSans.ttf"
            upstream_file = paths.upstream_dir() / "eink_display.py"
            for path in (unit, wrapper, font):
                path.unlink()
            upstream_file.write_text("# tampered\n")
            with dead_health_ports(), \
                    env(CHAOTIC_EINK_FONTS_DIR=None, CHAOTIC_EINK_REPO=str(home.path("no-repo")), PATH=f"{write_exe(home.path('fb/systemctl'), '#!/bin/sh\nexit 0\n').parent}:/usr/bin:/bin"):
                report = doctor.run_checks(fix=False, quick=True)
                failing = {c["id"] for c in report["checks"] if not c["ok"]}
                self.assertTrue({"generated_files", "integrity", "upstream", "fonts"} <= failing, failing)
                doctor.run_checks(fix=True, quick=True)
            self.assertTrue(unit.exists() and wrapper.exists() and font.exists())
            self.assertEqual(upstream_file.read_bytes(), (REPO / "upstream/eink_display.py").read_bytes())

    def test_orphaned_dropin_removed_and_retire_stock(self):
        with ScratchHome() as home:
            fake = FakeSystem(home, stock_files=False)
            try:
                handoff.install_dropin()
                apps = paths.applications_dir()
                apps.mkdir(parents=True, exist_ok=True)
                for name in ("jsaux-eink.desktop", "JSAUX E-INK.desktop"):
                    (apps / name).write_text("[Desktop Entry]\n")
                desktop = paths.desktop_dir() / "JSAUX E-INK.desktop"
                desktop.parent.mkdir(parents=True, exist_ok=True)
                desktop.write_text("[Desktop Entry]\n")
                check = doctor.check_stock(fix=False, retire=False, icons=False)
                self.assertFalse(check["ok"])
                self.assertIn("missing files", check["message"])
                check = doctor.check_stock(fix=True, retire=True, icons=False)
                self.assertTrue(check["fixed"])
                retired = paths.config_dir() / "retired-stock"
                self.assertTrue((retired / "JSAUX E-INK.desktop").exists())
                self.assertFalse(desktop.exists())
                self.assertFalse(templating.dropin_path().exists())
                self.assertIn("disable jsaux-eink-daemon.service", fake.calls())
                # stock unit gone entirely: a left-behind drop-in is removed by plain --fix
                units = json.loads(fake.state.read_text())
                units["units"]["jsaux-eink-daemon"]["LoadState"] = "not-found"
                fake.state.write_text(json.dumps(units))
                handoff.install_dropin()
                self.assertTrue(doctor.check_dropin(fix=True)["fixed"])
                self.assertFalse(templating.dropin_path().parent.exists())
            finally:
                fake.close()


class RealSystemdGuard(unittest.TestCase):
    """Scratch / dry-run processes never change real user units."""

    def test_scratch_home_refuses_state_changes_on_the_real_systemctl(self):
        from chaotic_eink import sysd
        with ScratchHome(), env(PATH="/usr/bin:/bin", CHAOTIC_EINK_ALLOW_REAL_SYSTEMD=None):
            sysd.check_allowed(("show", paths.STOCK_SERVICE_UNIT, "-pLoadState"))   # read-only: fine
            for verb in ("stop", "start", "enable", "disable", "restart", "reset-failed", "daemon-reload"):
                with self.assertRaises(sysd.RealSystemdRefused, msg=verb):
                    sysd.check_allowed((verb, paths.STOCK_SERVICE_UNIT))
            with self.assertRaises(handoff.HandoffError) as ctx:
                handoff.handoff_chaotic()
            self.assertIn("refused", str(ctx.exception))
            with self.assertRaises(handoff.HandoffError):
                handoff.handoff_stock()
            self.assertFalse(paths.owner_flag().exists())
            with env(CHAOTIC_EINK_ALLOW_REAL_SYSTEMD="1"):
                sysd.check_allowed(("stop", paths.STOCK_SERVICE_UNIT))

    def test_dry_run_env_alone_refuses(self):
        from chaotic_eink import sysd
        with env(CHAOTIC_EINK_HOME=None, CHAOTIC_EINK_DRY_RUN="1", PATH="/usr/bin:/bin",
                 CHAOTIC_EINK_ALLOW_REAL_SYSTEMD=None):
            with self.assertRaises(sysd.RealSystemdRefused):
                sysd.check_allowed(("stop", paths.STOCK_SERVICE_UNIT))
        with env(CHAOTIC_EINK_HOME=None, CHAOTIC_EINK_DRY_RUN=None, PATH="/usr/bin:/bin"):
            sysd.check_allowed(("stop", paths.STOCK_SERVICE_UNIT))   # normal installed case: allowed

    def test_fake_systemctl_on_path_is_allowed_and_cli_mcp_refuse(self):
        from chaotic_eink import cli, mcp_tools, sysd
        with ScratchHome() as home, env(CHAOTIC_EINK_ALLOW_REAL_SYSTEMD=None):
            fake = write_exe(home.path("fb/systemctl"), "#!/bin/sh\nexit 0\n")
            with env(PATH=f"{fake.parent}:/usr/bin:/bin"):
                sysd.check_allowed(("stop", paths.STOCK_SERVICE_UNIT))
            with env(PATH="/usr/bin:/bin"):
                self.assertEqual(cli.main(["service", "stop"]), 1)
                with self.assertRaises(mcp_tools.ToolError):
                    mcp_tools.call("eink_service", {"action": "restart"}, None)
                with self.assertRaises(mcp_tools.ToolError):
                    mcp_tools.call("eink_handoff", {"owner": "chaotic"}, None)
