# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""A real dry-run daemon (subprocess, simulated panel) driven over HTTP and the CLI."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from ._support import DaemonHarness, daemon_prefix, needs_site

STOCK_RPCS_ARGS = {
    "get_status": [], "get_control_state": [], "get_settings": [], "get_module_data": [], "get_agent_status": [],
    "get_display_options": [], "get_weather_location_options": [], "list_custom_assets": [],
    "list_photo_frame_files": [], "list_user_files": [""], "get_ui_surface_signals": [], "get_ip_location": [],
    "search_weather_locations": ["x"],
}


def _stock_pid():
    try:
        out = subprocess.run(["systemctl", "--user", "show", "jsaux-eink-daemon", "-pMainPID"], capture_output=True,
                             text=True, timeout=10).stdout.strip()
        return out.split("=", 1)[1]
    except (OSError, IndexError, subprocess.SubprocessError):
        return None


@needs_site
class DryRunDaemon(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock_pid_before = _stock_pid()
        cls.prefix = daemon_prefix("dryrun")
        cls.d = DaemonHarness(cls.prefix, transfer_sec=0.0).start()
        from PIL import Image, ImageDraw
        cls.image = cls.prefix / "Pictures/test.png"
        cls.image.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", (800, 600), "white")
        ImageDraw.Draw(img).ellipse((100, 100, 700, 500), fill="black")
        img.save(cls.image)

    @classmethod
    def tearDownClass(cls):
        cls.d.stop()
        import shutil
        shutil.rmtree(cls.prefix, ignore_errors=True)

    def _raw(self, path, *, method="GET", headers=None, body=None):
        req = urllib.request.Request(self.d.url + path, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_web_pages_cannot_reach_the_daemon(self):
        """Security: CSRF / DNS rebinding against the local daemon."""
        body = json.dumps({"args": ["dashboard", {}]}).encode()
        evil = {"Origin": "https://evil.example", "Content-Type": "application/json"}
        self.assertEqual(self._raw("/v1/rpc/chaotic_preview", method="POST", headers=evil, body=body), 403)
        simple = {"Content-Type": "text/plain"}       # a no-preflight "simple" request
        self.assertEqual(self._raw("/v1/rpc/chaotic_preview", method="POST", headers=simple, body=body), 403)
        rebind = {"Host": f"evil.example:{self.d.port}"}
        self.assertEqual(self._raw("/v1/chaotic/health", headers=rebind), 403)
        self.assertEqual(self._raw("/v1/chaotic/health"), 200)            # native client: fine

    def _get(self, path, headers=None):
        req = urllib.request.Request(self.d.url + path, headers=headers or {})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()

    def test_photo_albums_end_to_end(self):
        """Synthetic images only: albums live under the scratch prefix's Pictures folder."""
        import io
        import urllib.parse
        from PIL import Image, ImageDraw
        src = self.prefix / "album-src"
        (src / "sub").mkdir(parents=True, exist_ok=True)
        for i, (w, h) in enumerate(((1200, 800), (600, 900))):
            img = Image.new("RGB", (w, h), (40 + 60 * i, 90, 160))
            ImageDraw.Draw(img).rectangle((w // 4, h // 4, w // 2, h // 2), fill=(250, 240, 200))
            img.save(src / ("sub" if i else "") / f"syn{i}.jpg", quality=90)
        (src / "notes.txt").write_text("not a photo")
        added = self.d.rpc("chaotic_album_add", "Test Album", [str(src)])
        self.assertEqual(len(added["added"]), 2, added)
        again = self.d.rpc("chaotic_album_add", "Test Album", [str(src)])
        self.assertEqual(len(again["added"]), 0, "dedupe by content")
        album_root = self.prefix / "Pictures/Chaotic Albums/Test Album"
        self.assertTrue((album_root / "album.json").exists())
        data = self.d.rpc("chaotic_album_get", "Test Album")
        pid = data["photos"][0]["id"]
        self.assertTrue(data["photos"][0]["auto"], "auto-tuned on add")
        self.assertTrue((album_root / ".chaotic/pixel" / f"{pid}.png").exists())

        upload = Image.new("RGB", (400, 300), "white")
        ImageDraw.Draw(upload).ellipse((50, 50, 350, 250), fill="black")
        buf = io.BytesIO(); upload.save(buf, format="PNG")
        q = urllib.parse.urlencode({"album": "Test Album", "name": "../../evil name.png"})
        own = {"Origin": self.d.url, "Content-Type": "image/png"}
        self.assertEqual(self._raw(f"/v1/chaotic/albums/upload?{q}", method="POST", headers=own,
                                   body=buf.getvalue()), 403, "no upload header: refused")
        evil = {"Origin": "https://evil.example", "Content-Type": "image/png", "X-Chaotic-Upload": "1"}
        self.assertEqual(self._raw(f"/v1/chaotic/albums/upload?{q}", method="POST", headers=evil,
                                   body=buf.getvalue()), 403)
        ok = {**own, "X-Chaotic-Upload": "1"}
        self.assertEqual(self._raw(f"/v1/chaotic/albums/upload?{q}", method="POST", headers=ok,
                                   body=buf.getvalue()), 200)
        names = sorted(f.name for f in album_root.iterdir() if f.is_file())
        self.assertIn("evil name.png", names)
        self.assertFalse((self.prefix / "Pictures/evil name.png").exists())

        self.d.rpc("chaotic_album_photo", "Test Album", pid, adjust={"contrast": 30, "dither": "floyd"},
                   caption="Synthetic")
        self.assertEqual(self.d.rpc("chaotic_album_get", "Test Album")["photos"][0]["effective"]["dither"], "floyd")
        q = urllib.parse.urlencode({"album": "Test Album", "photo": pid})
        status, ctype, body = self._get(f"/v1/chaotic/albums/eink.png?{q}&adjust=%7B%22invert%22%3Atrue%7D")
        self.assertEqual((status, ctype), (200, "image/png"))
        with Image.open(io.BytesIO(body)) as frame:
            self.assertEqual(frame.size, (648, 480))
        with Image.open(io.BytesIO(self._get(f"/v1/chaotic/albums/pixel.png?{q}")[2])) as px:
            self.assertEqual(px.size, (64, 54))
        self.assertEqual(self._get(f"/v1/chaotic/albums/thumb.jpg?{q}&w=200")[1], "image/jpeg")
        self.assertEqual(self._raw("/v1/chaotic/albums/eink.png?album=..&photo=x"), 404)
        self.assertEqual(self._get("/ui/albums/")[0], 200)
        self.assertEqual(self._raw("/ui/albums/..%2Fdaemon.py"), 404)

        # Gaming-Mode folder browser: only Pictures/Downloads/Desktop/drives, thumbnails only of photos there
        roots = json.loads(self._get("/v1/chaotic/albums/browse")[2])["result"]["dirs"]
        self.assertIn("Pictures", [r["name"] for r in roots])
        listing = json.loads(self._get("/v1/chaotic/albums/browse?" + urllib.parse.urlencode(
            {"path": str(self.prefix / "Pictures")}))[2])["result"]
        self.assertNotIn("Chaotic Albums", [d["name"] for d in listing["dirs"]], "albums are not offered as a source")
        self.assertEqual(self._raw("/v1/chaotic/albums/browse?path=/etc"), 404)
        self.assertEqual(self._raw("/v1/chaotic/albums/browse-thumb?path=/etc/passwd"), 404)
        self.d.rpc("chaotic_album_settings", "Test Album", {"interval_sec": 5, "caption": "caption"})
        self.assertEqual(self.d.rpc("chaotic_album_get", "Test Album")["settings"]["interval_sec"], 60, "min 60 s")
        self.assert_fresh_frame("chaotic_album_show", "Test Album")
        self.assertEqual(self.d.rpc("chaotic_last_frame")["target"], ["chaotic", "album"])
        self.d.rpc("chaotic_clear_screen")
        with self.assertRaises(AssertionError):
            self.d.rpc("chaotic_album_delete", "Test Album")
        self.d.rpc("chaotic_album_delete", "Test Album", confirm=True)
        self.assertFalse(album_root.exists())
        self.assertTrue(list((self.prefix / ".local/share/Trash/files").glob("Test Album-*")))

    def test_preview_writes_only_inside_its_folder(self):
        outside = str(self.prefix / "victim.txt")
        with self.assertRaises(Exception):
            self.d.rpc("chaotic_preview", "dashboard", {}, outside)
        self.assertFalse(Path(outside).exists())

    def frame(self) -> dict:
        meta = json.loads((self.prefix / "state/last_frame.json").read_text())
        from PIL import Image
        with Image.open(meta["path"]) as image:
            meta["size"] = image.size
            meta["mode"] = meta.get("mode")
            meta["colors"] = image.convert("1").getcolors()
        return meta

    def assert_fresh_frame(self, call, *args, **kwargs):
        before = (self.prefix / "state/last_frame.json").read_text() if (self.prefix / "state/last_frame.json").exists() else ""
        self.assertTrue(self.d.rpc(call, *args, **kwargs), call)
        meta = self.frame()
        self.assertNotEqual((self.prefix / "state/last_frame.json").read_text(), before, f"{call} produced no new frame")
        self.assertEqual(meta["size"], (648, 480))
        self.assertEqual(len(meta["colors"]), 2, f"{call}: frame is blank")
        self.assertTrue(meta["dry_run"])
        return meta

    def test_health_and_simulated_connection(self):
        health = self.d.health()
        self.assertTrue(health["dry_run"])
        self.assertEqual(health["owner"], "stock")
        self.assertFalse(health["standby"])
        status = self.d.rpc("get_status")
        self.assertTrue(status["connected"])

    def test_every_screen_renders_a_frame(self):
        self.assert_fresh_frame("send_dashboard")
        self.assert_fresh_frame("send_clock")
        self.assert_fresh_frame("send_weather", 0, 0)
        self.assert_fresh_frame("send_deck_status")
        for module in (0, 1, 2, 3, 4, 5, 7):
            with self.subTest(module=module):
                self.assert_fresh_frame("send_module", module)
        self.assert_fresh_frame("send_custom_file", str(self.image), "test")
        self.assert_fresh_frame("send_module", 6)
        self.assert_fresh_frame("send_image", str(self.image))
        self.assert_fresh_frame("chaotic_push_text", "Title", "Body text", hold=False)
        last = self.d.rpc("chaotic_last_frame")
        self.assertTrue(last["transport_confirmed"])

    def test_parity_sweep_of_read_rpcs(self):
        for method, args in STOCK_RPCS_ARGS.items():
            with self.subTest(method=method):
                self.d.rpc(method, *args)

    def test_settings_and_modes(self):
        self.assertTrue(self.d.rpc("save_settings", {"display_time_format": "24", "weather_temperature_unit": "celsius"}))
        self.assertEqual(self.d.rpc("get_settings")["display_time_format"], "24")
        self.d.rpc("set_timeline_sec", 600)
        self.d.rpc("set_mode", "clock", 5)
        self.d.rpc("set_custom_slideshow_enabled", False)
        self.d.rpc("set_module_data", "P6", {"title": "x", "body": "y"})
        self.d.rpc("set_photo_frame_folder", str(self.image.parent))
        files = self.d.rpc("list_photo_frame_files")
        self.assertTrue(files)
        self.d.rpc("set_photo_frame_selected_file", files[0]["path"])
        self.d.rpc("send_next_photo_frame_file")
        imported = self.d.rpc("import_custom_asset", str(self.image))
        self.assertTrue(imported)
        assets = self.d.rpc("list_custom_assets")
        self.assertTrue(assets)
        self.d.rpc("set_custom_selected_path", assets[0]["path"])
        self.d.rpc("send_next_custom_file")

    def test_push_image_hold_becomes_the_custom_target(self):
        result = self.d.rpc("chaotic_push_image", path=str(self.image), fit="cover", dither=True, hold=True)
        self.assertTrue(result["ok"])
        self.assertTrue(Path(result["path"]).name.startswith("chaotic-push-"))
        self.assertEqual(self.d.rpc("get_settings")["custom_selected_path"], result["path"])
        sha = self.frame()["sha256"]
        self.d.rpc("refresh_now")
        self.assertEqual(self.frame()["sha256"], sha, "refresh reproduces the held image")

    def test_chaotic_screens_and_badge(self):
        self.assertTrue(self.d.rpc("chaotic_show_screen", "note", {"title": "Hello", "body": "badge test"}))
        plain = self.frame()["sha256"]
        self.d.rpc("chaotic_set_config", {"agent": {"min_push_interval_sec": 0}})
        self.d.rpc("chaotic_agent_event", {"provider": "claude", "session_id": "t", "hook_event_name": "UserPromptSubmit"})
        deadline = time.time() + 15
        while time.time() < deadline and self.frame().get("badge") != "working":
            time.sleep(0.3)
        meta = self.frame()
        self.assertEqual(meta["badge"], "working")
        self.assertNotEqual(meta["sha256"], plain)
        self.assertEqual(self.d.rpc("chaotic_last_frame")["target"], ["chaotic", "note"], "the chosen screen stays up")
        self.d.rpc("clear_agent_status")
        self.d.rpc("chaotic_clear_screen")

    def test_module_origins_and_sys_path(self):
        self.d.rpc("send_clock")
        info = self.d.rpc("chaotic_info")
        self.assertEqual(info["module_leaks"], [])
        self.assertFalse([p for p in info["sys_path"] if "site-packages" in p])
        self.assertEqual([p for p in info["sys_path"] if not os.path.exists(p) and not p.endswith(".zip")], [],
                         "no dead sys.path entries (upstream/py_modules)")
        self.assertEqual(info["transport"]["mode"], "sim")
        self.assertIn("refresh", info)

    def test_websocket_receives_status_after_a_send(self):
        import aiohttp

        async def scenario():
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(self.d.url + "/v1/events") as ws:
                    for _ in range(3):  # daemon_ready, status_update, control_state_update on connect
                        await asyncio.wait_for(ws.receive_json(), 5)
                    await asyncio.get_running_loop().run_in_executor(None, lambda: self.d.rpc("send_clock"))
                    seen = set()
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and not {"status_update", "control_state_update"} <= seen:
                        message = await asyncio.wait_for(ws.receive_json(), 5)
                        seen.add(message["event"])
                    return seen

        self.assertTrue({"status_update", "control_state_update"} <= asyncio.run(scenario()))

    def test_refresh_policy_rpcs(self):
        self.assertEqual(self.d.rpc("chaotic_set_refresh", mode="fast", fast_min_gap_sec=5)["mode"], "fast")
        self.assertEqual(self.d.rpc("chaotic_set_refresh", mode="scheduled", live_interval_sec=120)["live_interval_sec"], 120)
        self.d.rpc("chaotic_set_refresh", live_interval_sec=60)

    def test_rotation_rejects_screen_items(self):
        with self.assertRaises(AssertionError):
            self.d.rpc("chaotic_set_rotation", True, 5, ["screen:note"])
        rotation = self.d.rpc("chaotic_set_rotation", False, 10, ["module:0", "module:4"])
        self.assertEqual(rotation["items"], ["module:0", "module:4"])

    def test_cli_commands(self):
        for argv in (["status"], ["--json", "info"], ["show", "clock"], ["refresh"], ["screens", "list"],
                     ["rotation", "show"], ["refresh-rate", "show"], ["config", "get"], ["agent", "status"],
                     ["settings", "get", "mode"], ["last-frame"], ["weather", "ip-location"], ["assets", "list"],
                     ["connect"], ["events", "--limit", "5"]):
            with self.subTest(argv=argv):
                proc = self.d.cli(*argv)
                self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.prefix / "preview.png"
        proc = self.d.cli("preview", "dashboard", "-o", str(out))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out.exists())
        proc = self.d.cli("display-options")
        self.assertEqual(proc.returncode, 0)
        self.assertLess(len(proc.stdout), 64_000)
        zones = json.loads(self.d.cli("--json", "display-options", "--section", "zones", "--query", "new_york").stdout)
        self.assertGreaterEqual(zones["total"], 1)

    def test_cli_exit_codes(self):
        self.assertEqual(self.d.cli("rpc", "no_such_method").returncode, 1)
        proc = self.d.cli("status", extra_env={"CHAOTIC_EINK_PORT": "9"})
        self.assertEqual(proc.returncode, 2)

    def test_decky_preflight_writes_nothing_and_backup_copies(self):
        stock = self.prefix / "homebrew/settings/jsaux-eink-display"
        stock.mkdir(parents=True, exist_ok=True)
        (stock / "settings.json").write_text('{"mode": "dashboard"}')

        def tree_hash():
            digest = hashlib.sha256()
            for path in sorted((self.prefix / "config").rglob("*")):
                if path.is_file():
                    digest.update(str(path).encode() + path.read_bytes())
            return digest.hexdigest()

        before = tree_hash()
        proc = self.d.cli("--json", "decky-preflight")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertFalse(report["safe_to_remove_decky"], "owner is stock in this scratch prefix")
        self.assertIn("owner_is_chaotic", report["blocking"])
        self.assertEqual(tree_hash(), before)
        proc = self.d.cli("--json", "decky-preflight", "--backup")
        self.assertTrue(json.loads(proc.stdout)["created"])
        self.assertTrue(list((self.prefix / "config").glob("stock-settings-backup-*/settings.json")))

    def test_stock_daemon_untouched(self):
        self.assertEqual(_stock_pid(), self.stock_pid_before)


@needs_site
class TimedTransfers(unittest.TestCase):
    """3 s simulated transfers: progress events, locks, job dedup, control-state revisions."""

    @classmethod
    def setUpClass(cls):
        cls.prefix = daemon_prefix("timed")
        cls.d = DaemonHarness(cls.prefix, transfer_sec=3.0).start()

    @classmethod
    def tearDownClass(cls):
        cls.d.stop()
        import shutil
        shutil.rmtree(cls.prefix, ignore_errors=True)

    def test_simulated_transfer_takes_time_and_emits_progress(self):
        since = self.d.rpc("chaotic_events", 0, 0, 1)["last_seq"]
        start = time.monotonic()
        self.assertTrue(self.d.rpc("send_clock"))
        self.assertGreaterEqual(time.monotonic() - start, 2.5)
        events = self.d.rpc("chaotic_events", since, 0, 500)["events"]
        progress = [e["payload"] for e in events if e["event"] == "progress"]
        self.assertEqual(progress[0], 5)
        self.assertEqual(progress[-1], 100)
        states = [e["payload"].get("state") for e in events if e["event"] == "display_state"]
        self.assertIn("complete", states)

    def test_job_dedup_one_transfer(self):
        a = self.d.rpc("chaotic_job_start", "send_dashboard", [], {})
        b = self.d.rpc("chaotic_job_start", "send_dashboard", [], {})
        self.assertEqual(a["job_id"], b["job_id"])
        self.assertTrue(b["deduplicated"])
        done = self.d.rpc("chaotic_job_status", a["job_id"], 30)
        self.assertEqual(done["state"], "done")
        self.assertTrue((self.prefix / "state/jobs" / f"{a['job_id']}.json").exists())

    def test_job_publishes_control_state_revision(self):
        since = self.d.rpc("chaotic_events", 0, 0, 1)["last_seq"]
        job = self.d.rpc("chaotic_job_start", "send_clock", [], {})
        self.d.rpc("chaotic_job_status", job["job_id"], 30)
        events = self.d.rpc("chaotic_events", since, 0, 500)["events"]
        revisions = [e["payload"]["revision"] for e in events if e["event"] == "control_state_update"]
        self.assertTrue(revisions)

    def test_newest_foreground_request_wins_and_waits_for_the_lock(self):
        results = {}

        def first():
            results["first"] = self.d.rpc("send_clock")

        thread = threading.Thread(target=first)
        thread.start()
        time.sleep(0.8)
        start = time.monotonic()
        results["second"] = self.d.rpc("send_dashboard")   # foreground: waits for the lock
        waited = time.monotonic() - start
        thread.join()
        # upstream semantics: the newest foreground request wins; the older one is
        # discarded as stale, and the new one waits for the frame on the wire
        self.assertFalse(results["first"])
        self.assertTrue(results["second"])
        self.assertGreater(waited, 1.5)
