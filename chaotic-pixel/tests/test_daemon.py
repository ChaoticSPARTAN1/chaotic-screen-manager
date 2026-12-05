# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Dev daemon end to end: HTTP safety, ops against the virtual panel, the ownership state machine
(fake systemd + fake stock HTTP daemon), uploads and the scheduler."""

from __future__ import annotations

import http.client
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests import _util
from chaotic_pixel.api.client import call
from chaotic_pixel.core import log
from chaotic_pixel.core.config import Config
from chaotic_pixel.core.daemon import App
from chaotic_pixel.core.owner import DevSystemd, OwnerManager
from chaotic_pixel.devtools.virtual_panel import VirtualPanel
from chaotic_pixel.paths import STOCK_UNIT, Paths

log.setup(None, stderr=False)


class FakeStock:
    """Stand-in for the stock daemon's HTTP API (/health, /v1/device)."""

    def __init__(self, connected=True):
        self.connected = connected
        self.up = False
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if not outer.up:
                    self.send_response(503)
                    self.end_headers()
                    return
                body = {"/health": {"ok": True}, "/v1/device": {"connected": outer.connected}}.get(self.path, {})
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class DaemonCase(unittest.TestCase):
    stock_connected = True

    def setUp(self):
        self._env = _util.scratch_env(CHAOTIC_PIXEL_PORT="0")   # bind an ephemeral port: no free-port race
        self.tmp = self._env.__enter__()
        self.vp = VirtualPanel()
        self.stock = FakeStock(self.stock_connected)
        self.systemd = DevSystemd()
        self.systemd.units[STOCK_UNIT] = {"active": "active", "enabled": "enabled"}
        self.systemd.on_start[STOCK_UNIT] = lambda: setattr(self.stock, "up", True)
        self.stock.up = True
        paths = Paths.from_env()
        fake_daemon = paths.stock_daemon   # stock_viable() needs an executable stock daemon file
        fake_daemon.parent.mkdir(parents=True, exist_ok=True)
        fake_daemon.write_text("#!/bin/sh\nexit 0\n")
        fake_daemon.chmod(0o755)
        self.app = App(paths, systemd=self.systemd, port_device=self.vp.slave_path, power_monitor=False,
                       owner_kwargs={"stock_port": self.stock.port, "lock_dir": str(self.tmp)})
        # simulated stock daemon stops serving when its unit is disabled/stopped
        orig_disable, orig_stop = self.systemd.disable_now, self.systemd.stop

        def disable_now(unit):
            orig_disable(unit)
            if unit == STOCK_UNIT:
                self.stock.up = False

        def stop(unit):
            orig_stop(unit)
            if unit == STOCK_UNIT:
                self.stock.up = False
        self.systemd.disable_now, self.systemd.stop = disable_now, stop
        self.app.run_doctor_in_service = False   # deterministic: tests call app.run_doctor() themselves
        self.app.start()
        port = self.app.http.server_address[1]
        os.environ["CHAOTIC_PIXEL_PORT"] = str(port)   # for CLI/MCP/hook subprocesses
        self.url = f"http://127.0.0.1:{port}"

    def tearDown(self):
        self.app.shutdown()
        self.vp.close()
        self.stock.close()
        self._env.__exit__(None, None, None)

    def op(self, _op, **params):
        return call(self.url, _op, params, timeout=60)

    def raw(self, method, path, body=b"", headers=None):
        port = int(self.url.rsplit(":", 1)[1])
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {"Host": f"127.0.0.1:{port}"}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data


class HttpSafetyTests(DaemonCase):
    def test_host_and_origin_checks(self):
        port = int(self.url.rsplit(":", 1)[1])
        st, _ = self.raw("GET", "/health", headers={"Host": "evil.example:80"})
        self.assertEqual(st, 403)
        st, _ = self.raw("POST", "/v1/op/get_status", b"{}", {"Content-Type": "application/json",
                                                               "Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, _ = self.raw("POST", "/v1/op/get_status", b"{}", {"Content-Type": "application/json",
                                                               "Origin": f"http://127.0.0.1:{port}"})
        self.assertEqual(st, 200)
        st, _ = self.raw("POST", "/v1/op/get_status", b"{}", {"Content-Type": "text/plain"})
        self.assertEqual(st, 415)

    def test_body_limits_and_upload(self):
        big = json.dumps({"text": "x" * (2 << 20)}).encode()
        st, data = self.raw("POST", "/v1/op/show_text", big, {"Content-Type": "application/json"})
        self.assertEqual(st, 413)
        payload = os.urandom(3 << 20)
        st, data = self.raw("PUT", "/v1/upload/blob.bin", payload, {"Content-Type": "application/octet-stream"})
        self.assertEqual(st, 200)
        res = json.loads(data)
        self.assertEqual(os.path.getsize(res["path"]), len(payload))

    def test_ui_and_fixed_routes(self):
        st, data = self.raw("GET", "/ui/")
        self.assertEqual(st, 200)
        self.assertIn(b"Chaotic Pixel", data)
        st, data = self.raw("GET", "/v1/preview.png?scale=2")
        self.assertEqual((st, data[:4]), (200, b"\x89PNG"))
        st, data = self.raw("GET", "/v1/ops")
        self.assertEqual(len(json.loads(data)["ops"]), len(self.app.registry.ops))
        st, _ = self.raw("GET", "/ui/../../../etc/passwd")
        self.assertEqual(st, 404)


class AdminTokenTests(DaemonCase):
    """Ops that change which program runs need the per-boot token over HTTP (security)."""

    def post(self, name, params, headers=None):
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        st, data = self.raw("POST", f"/v1/op/{name}", json.dumps(params).encode(), h)
        return st, json.loads(data)

    def test_token_file_is_private_and_matches(self):
        from chaotic_pixel.core import admin_token
        f = admin_token.token_path(self.app.paths)
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertEqual(f.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(f.read_text(), self.app.admin_token)
        self.assertEqual(admin_token.read(self.app.paths), self.app.admin_token)
        self.assertGreaterEqual(len(self.app.admin_token), 40)

    def test_admin_ops_refused_without_token(self):
        flagged = {o.name for o in self.app.registry if o.admin}
        self.assertTrue({"codex_set_path", "config_import", "app_install", "app_rollback", "runtime_bootstrap",
                         "adopt_codex", "mcp_register", "hooks_install"} <= flagged, flagged)
        evil = self.tmp / "x" / "codex"
        evil.parent.mkdir()
        evil.write_text("#!/bin/sh\nexit 0\n")
        evil.chmod(0o755)
        for name, params in [("codex_set_path", {"path": str(evil), "confirm": True}),
                             ("config_import", {"config": {}, "confirm": True}),
                             ("app_install", {"source": str(self.tmp), "dry_run": True, "confirm": True}),
                             ("runtime_bootstrap", {"dry_run": True, "confirm": True}),
                             ("adopt_codex", {"source": "path", "path": str(evil), "dry_run": True,
                                              "confirm": True})]:
            for headers in ({}, {"X-Chaotic-Token": "wrong"}, {"X-Chaotic-Token": ""}):
                st, body = self.post(name, params, headers)
                self.assertEqual((st, body["error"]), (403, "admin_token_required"), (name, headers))
        self.assertEqual(self.app.config.settings.get("agent", {}).get("codex_path", ""), "")
        # ordinary ops need no token
        self.assertEqual(self.post("get_status", {})[0], 200)

    def test_token_allows_and_clients_send_it(self):
        st, body = self.post("codex_set_path", {"path": "", "confirm": True},
                             {"X-Chaotic-Token": self.app.admin_token})
        self.assertEqual((st, body["codex_path"]), (200, "(auto)"))
        # the CLI reads the token file and sends it (codex_set_path is a daemon op now)
        import contextlib
        import io
        from chaotic_pixel import cli
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = cli.main(["codex_set_path", "--path", "", "--confirm"])
        self.assertEqual(rc, 0, out.getvalue())
        # so does the MCP server (codex_set_path used to fail there: LocalContext has no .config)
        from chaotic_pixel.mcp.server import McpServer
        from chaotic_pixel.ops import load_all
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "codex_set_path", "arguments": {"path": "", "confirm": True}}}]
        mout = io.StringIO()
        McpServer(load_all(), out=mout).serve(io.StringIO("".join(json.dumps(m) + "\n" for m in msgs)))
        replies = {m["id"]: m for m in map(json.loads, mout.getvalue().splitlines())}
        self.assertFalse(replies[2]["result"]["isError"], replies[2])
        self.assertIn("(auto)", replies[2]["result"]["content"][0]["text"])

    def test_config_import_keeps_codex_path(self):
        good = self.tmp / "bin" / "codex"
        good.parent.mkdir()
        good.write_text("#!/bin/sh\nexit 0\n")
        good.chmod(0o755)
        tok = {"X-Chaotic-Token": self.app.admin_token}
        self.assertEqual(self.post("codex_set_path", {"path": str(good), "confirm": True}, tok)[0], 200)
        cfg = self.app.config.export()
        cfg["settings"]["agent"]["codex_path"] = "/bin/sh"
        cfg["settings"]["time_format"] = "24h"
        st, body = self.post("config_import", {"config": cfg, "confirm": True}, tok)
        self.assertEqual(st, 200, body)
        self.assertTrue(body["codex_path_ignored"])
        self.assertEqual(self.app.config.settings["agent"]["codex_path"], os.path.realpath(good))
        self.assertEqual(self.app.config.settings["time_format"], "24h")
        st, body = self.post("config_import", {"config": {"settings": {}}, "confirm": True}, tok)
        self.assertEqual(self.app.config.settings["agent"]["codex_path"], os.path.realpath(good))

    def test_token_file_removed_at_shutdown_only_if_ours(self):
        from chaotic_pixel.core import admin_token
        f = admin_token.token_path(self.app.paths)
        admin_token.remove(self.app.paths, "someone-else")
        self.assertTrue(f.exists())
        admin_token.remove(self.app.paths, self.app.admin_token)
        self.assertFalse(f.exists())


class BrowserGuardTests(DaemonCase):
    def raw_headers(self, method, path, headers=None, body=b""):
        port = int(self.url.rsplit(":", 1)[1])
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {"Host": f"127.0.0.1:{port}"}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        r.read()
        c.close()
        return r.status, {k.lower(): v for k, v in r.getheaders()}

    def test_cross_and_same_site_requests_refused(self):
        for site in ("cross-site", "same-site", "Cross-Site"):
            self.assertEqual(self.raw_headers("GET", "/ui/", {"Sec-Fetch-Site": site})[0], 403, site)
            self.assertEqual(self.raw_headers("GET", "/v1/preview.png", {"Sec-Fetch-Site": site})[0], 403, site)
            st, _ = self.raw("POST", "/v1/op/set_screen", b'{"id":"clock"}',
                             {"Content-Type": "application/json", "Sec-Fetch-Site": site})
            self.assertEqual(st, 403, site)
        for site in (None, "none", "same-origin"):
            h = {"Sec-Fetch-Site": site} if site else {}
            self.assertEqual(self.raw_headers("GET", "/ui/", h)[0], 200, site)
            st, _ = self.raw("POST", "/v1/op/get_status", b"{}", {"Content-Type": "application/json", **h})
            self.assertEqual(st, 200, site)

    def test_ui_cannot_be_framed(self):
        for path in ("/ui/", "/ui/app.js", "/ui/style.css"):
            st, h = self.raw_headers("GET", path)
            self.assertEqual(st, 200, path)
            self.assertEqual(h["x-frame-options"], "DENY")
            csp = h["content-security-policy"]
            for part in ("frame-ancestors 'none'", "script-src 'self'", "object-src 'none'", "base-uri 'none'"):
                self.assertIn(part, csp)

    def test_pad_replay_needs_test_mode(self):
        os.environ.pop("CHAOTIC_PIXEL_PAD_TEST", None)
        st, data = self.raw("GET", "/v1/pad-test")
        self.assertEqual((st, json.loads(data)["enabled"]), (200, False))
        os.environ["CHAOTIC_PIXEL_PAD_TEST"] = "1"
        try:
            self.assertTrue(json.loads(self.raw("GET", "/v1/pad-test")[1])["enabled"])
        finally:
            os.environ.pop("CHAOTIC_PIXEL_PAD_TEST", None)


class OwnershipTests(DaemonCase):
    def test_shadow_until_takeover_then_drives_panel(self):
        time.sleep(0.5)
        self.assertEqual(self.op("get_status")["owner"], "stock")
        self.assertEqual(self.vp.state.gifs, [], "shadow mode must not write to the device")
        self.assertIn("confirm", self.op("takeover").get("message", ""))
        r = self.op("takeover", confirm=True)
        self.assertTrue(r["ok"], r)
        self.assertIn(("disable --now", STOCK_UNIT), self.systemd.calls)
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) >= 1 and s.power, 5))
        brightness_bytes = [p[0] for (t, c, p) in self.vp.state.commands if (t, c) == (1, 2)]
        self.assertEqual(brightness_bytes[0:1], [5], "first hardware brightness must be the dim byte 5")
        self.assertLessEqual(max(brightness_bytes), 80)
        self.assertTrue(self.app.owner.marker_valid())

    def test_second_takeover_changes_nothing(self):
        """Re-running setup must keep the recorded stock state that handback restores."""
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) >= 1, 5))
        recorded = self.app.owner.owner()
        calls = len(self.systemd.calls)
        r = self.op("takeover", confirm=True)
        self.assertTrue(r["ok"], r)
        self.assertFalse(r.get("changed", True))
        self.assertEqual(self.app.owner.owner(), recorded)
        self.assertEqual(len(self.systemd.calls), calls, "no unit changes on a repeat takeover")

    def test_handback_commits_after_connected(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        r = self.op("handback", confirm=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.app.owner.owner()["owner"], "stock")
        self.assertIn(("start", STOCK_UNIT), self.systemd.calls)
        self.assertIn(("enable", STOCK_UNIT), self.systemd.calls)
        self.assertFalse(self.app.paths.marker_file.exists())
        self.assertFalse(self.app.hw.state.connected)

    def test_marker_invalid_state_and_fix(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        self.app.paths.marker_file.write_text("tampered\n")
        ok, reason = self.app.owner.may_open()
        self.assertFalse(ok)
        self.assertIn("owner_chaotic_marker_invalid", reason)
        self.assertEqual(self.app.owner.check_conflict(False), "owner_chaotic_marker_invalid")
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        self.assertIsNone(self.app.owner.check_conflict(True))

    def test_stock_reenabled_is_reported_not_obeyed(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        self.systemd.units[STOCK_UNIT]["enabled"] = "enabled"
        self.assertEqual(self.app.owner.check_conflict(True), "stock_reenabled")
        self.assertTrue(self.app.hw.state.connected, "we keep the port")

    def test_handback_refused_when_stock_not_viable(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        del self.systemd.units[STOCK_UNIT]
        r = self.op("handback", confirm=True)
        self.assertEqual(r["error"], "stock_not_viable")
        self.assertEqual(self.app.owner.owner()["owner"], "chaotic")
        self.assertTrue(self.app.hw.state.connected)


class HandbackRollbackTests(DaemonCase):
    stock_connected = False

    def test_rollback_when_stock_never_connects(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        mgr: OwnerManager = self.app.owner
        orig = mgr.finish_handback
        mgr.finish_handback = lambda hw, stop_service=False, start=True, wait_s=20.0: orig(hw, stop_service, start, 1.0)
        r = self.op("handback", confirm=True)
        self.assertEqual(r["error"], "stock_not_connected")
        self.assertEqual(mgr.owner()["owner"], "chaotic")
        self.assertIn(("stop", STOCK_UNIT), self.systemd.calls)
        deadline = time.time() + 5
        while time.time() < deadline and not self.app.hw.state.connected:
            time.sleep(0.1)
        self.assertTrue(self.app.hw.state.connected, "port re-acquired on the simulator")

    def test_resume_pending_finishes_decision(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        self.app.paths.handback_pending.write_text("{}")
        res = self.app.owner.resume_pending(self.app.hw)
        self.assertFalse(res["ok"])
        self.assertEqual(self.app.owner.owner()["owner"], "chaotic")
        self.assertFalse(self.app.paths.handback_pending.exists())


class OpsTests(DaemonCase):
    def test_brightness_range_reaches_panel_and_survives_config_reload(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        self.assertTrue(self.vp.wait_for(lambda s: s.brightness == 30, 5))
        self.assertTrue(self.op("update_settings", patch={"brightness_range": "full"})["ok"])
        self.assertTrue(self.vp.wait_for(lambda s: s.brightness == 100, 5))
        deadline = time.monotonic() + 3
        while self.op("get_status")["last_sent_hw_brightness"] != 100:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        self.assertEqual(Config(self.app.config.path).get("settings.brightness_range"), "full")
        saved = json.loads(self.app.config.path.read_text())
        self.assertEqual(saved["brightness_range"], "full")
        self.assertNotIn("brightness_range", saved["settings"])  # accepted by the older settings schema
        for percent in (45, 1, 0, 100):
            self.assertEqual(self.op("set_brightness", percent=percent)["hw_brightness"], percent)
            self.assertTrue(self.vp.wait_for(lambda s: s.brightness == percent, 5))
        self.assertTrue(self.op("update_settings", patch={"brightness_range": "port"})["ok"])
        self.assertTrue(self.vp.wait_for(lambda s: s.brightness == 30, 5))

    def test_content_ops_reach_the_panel(self):
        self.assertTrue(self.op("takeover", confirm=True)["ok"])
        for name, params in [("set_screen", {"id": "dashboard"}), ("show_text", {"text": "HI", "duration_s": 5}),
                             ("notify", {"text": "hello", "duration_s": 3}), ("set_brightness", {"percent": 50}),
                             ("countdown_start", {"preset": "5m"}), ("stopwatch_start", {}),
                             ("agent_event", {"source": "claude", "event": "UserPromptSubmit"}),
                             ("draw", {"ops": [{"op": "rect", "x": 1, "y": 1, "w": 5, "h": 5, "color": "#ff0000"}],
                                       "duration_s": 2}),
                             ("screen_cycle", {}), ("asset_select", {"name": "heart"}), ("clear_override", {})]:
            r = self.op(name, **params)
            self.assertTrue(r.get("ok"), (name, r))
        self.assertTrue(self.vp.wait_for(lambda s: s.brightness == 15, 3))
        # rapid ops coalesce (latest content wins, >= 250 ms between uploads), so expect a few uploads
        self.assertTrue(self.vp.wait_for(lambda s: len(s.gifs) >= 2, 8))
        self.assertEqual(self.vp.state.session_errors, [])

    def test_agent_badge_not_takeover(self):
        self.op("set_screen", id="clock")
        time.sleep(0.4)
        self.op("agent_event", source="codex", event="PermissionRequest", session_id="x")
        time.sleep(0.6)
        self.assertEqual(self.app.scheduler.last_view["screen"], "clock", "screen stays up")
        self.assertEqual(self.app.scheduler.last_view["badge"], {"state": "needs_input", "source": "codex"})
        content = self.app.hw.current
        x, y, w, h = self.app.screens.get("clock").badge_slot
        lit = [content.frames[0].get(x + i, y + j) for i in range(w) for j in range(h)]
        self.assertTrue(any(c != (0, 0, 0) for c in lit), "Codex ring drawn in the slot")
        self.assertGreaterEqual(len(content.frames), 2, "needs_input blinks (folded into the clock's own animation)")

    def test_settings_validation_and_preview(self):
        self.assertEqual(self.op("update_settings", patch={"timezone": "Mars/Base"})["error"], "invalid_params")
        r = self.op("update_settings", patch={"agent.overlay": "off", "time_format": "24h"})
        self.assertEqual(r["settings"]["agent"]["overlay"], "off")
        r = self.op("get_preview", scale=1)
        self.assertTrue(r["png_base64"])

    def test_temporary_override_expires(self):
        self.op("set_screen", id="clock")
        self.op("set_screen", id="weather", duration_s=1)
        time.sleep(0.4)
        self.assertEqual(self.app.scheduler.last_view["screen"], "weather")
        time.sleep(1.2)
        self.assertEqual(self.app.scheduler.last_view["screen"], "clock")


    def test_preview_never_returns_the_previous_screen(self):
        for sid in ("clock", "dashboard", "system", "clock", "weather", "dashboard"):
            self.op("set_screen", id=sid)
            r = self.op("get_preview", scale=1)        # immediately, no sleep
            self.assertFalse(r["pending"], r.get("view"))
            self.assertEqual(r["label"], sid)
            self.assertEqual(r["view"]["screen"], sid)

    def test_status_reports_unknown_holders_compactly(self):
        st = self.op("get_status")
        u = st["unknown_tty_holders"]
        self.assertEqual(set(u), {"count", "examples"})
        self.assertLessEqual(len(u["examples"]), 5)
        self.assertLess(len(json.dumps(st)), 6000)


class InServiceDoctorTests(DaemonCase):
    def test_start_doctor_heals_our_files_and_surfaces_in_status(self):
        st = self.op("get_status")
        self.assertEqual(st["health"], {"checked": False})
        state = self.app.paths.state_dir
        (state / "BROKEN").write_text("Sat Nov 14 00:00:00 UTC 2026\n")
        cache = self.app.paths.cache_dir / "python"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text("/nonexistent/python3\nx:1:2\n")
        rep = self.app.run_doctor(full=False)
        ids = {c["id"] for c in rep["checks"]}
        self.assertIn("broken_marker", ids)
        self.assertIn("interpreter_cache", ids)
        self.assertEqual({h["heal"] for h in rep["healed"]}, {"broken_marker_removed", "interpreter_cache_removed"})
        self.assertFalse((state / "BROKEN").exists())
        self.assertFalse(cache.exists())
        self.assertTrue(self.app.paths.doctor_file.exists())
        h = self.op("get_status")["health"]
        self.assertTrue(h["checked"])
        self.assertIn("private_runtime", h["warnings"])   # no private runtime in the scratch home
        self.assertIsInstance(h["critical"], list)

    def test_os_update_triggers_full_pass(self):
        from chaotic_pixel.core import doctor
        from chaotic_pixel.core.fsutil import write_json
        write_json(self.app.paths.state_dir / "os-release.seen", {"VERSION_ID": "0", "BUILD_ID": "old"})
        self.assertTrue(doctor.os_changed(self.app.paths))
        calls = []
        self.app.run_doctor_in_service = True
        self.app._doctor_async = lambda full: calls.append(full)
        self.app._last_os_check = -1e9
        self.app.slow_tick()
        self.assertEqual(calls, [True])


if __name__ == "__main__":
    unittest.main()
