# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The Chaotic E-Ink daemon: upstream's aiohttp app + core, with Chaotic routes and
services wired in.  Started by the launcher (``daemon`` role) on a probed
runtime site; never run directly from the repo tree.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from . import __version__, config as config_mod, health, paths
from .fsutil import atomic_write_json

LOG = logging.getLogger("chaotic-eink.daemon")

UPSTREAM_EXTRA_RPC = frozenset({"send_image", "send_deck_status", "get_ui_surface_signals",
                                "send_next_photo_frame_file"})
CHAOTIC_RPC = frozenset({
    "chaotic_info", "chaotic_get_config", "chaotic_set_config", "chaotic_get_refresh", "chaotic_set_refresh",
    "chaotic_preview", "chaotic_last_frame", "chaotic_push_image", "chaotic_push_text",
    "chaotic_list_screens", "chaotic_show_screen", "chaotic_clear_screen", "chaotic_get_rotation",
    "chaotic_set_rotation", "chaotic_agent_event", "chaotic_agent_state", "chaotic_doctor",
    "chaotic_job_start", "chaotic_job_status", "chaotic_events",
    "chaotic_album_list", "chaotic_album_get", "chaotic_album_create", "chaotic_album_rename", "chaotic_album_delete",
    "chaotic_album_settings", "chaotic_album_add", "chaotic_album_photo", "chaotic_album_retune", "chaotic_album_remove_photo", "chaotic_album_reorder", "chaotic_album_preview", "chaotic_album_show", "chaotic_album_show_pixel", "chaotic_album_retune_all",
})
EXTRA_MUTATIONS = frozenset({
    "send_image", "send_deck_status", "send_next_photo_frame_file", "chaotic_set_config",
    "chaotic_set_refresh", "chaotic_push_image", "chaotic_push_text", "chaotic_show_screen",
    "chaotic_clear_screen", "chaotic_set_rotation", "chaotic_agent_event", "clear_agent_status",
    "set_agent_status", "chaotic_album_create", "chaotic_album_rename", "chaotic_album_delete",
    "chaotic_album_settings", "chaotic_album_add", "chaotic_album_photo", "chaotic_album_retune",
    "chaotic_album_remove_photo", "chaotic_album_reorder", "chaotic_album_show", "chaotic_album_show_pixel", "chaotic_album_retune_all",
})
# RPCs a job may run (everything except the job/event plumbing itself).
JOB_EXCLUDED = frozenset({"chaotic_job_start", "chaotic_job_status", "chaotic_events"})
DRY_RUN_SETTINGS = {"device_address": "00:00:00:00:00:00", "connection_enabled": True,
                    "device_name": "JSAUX E-INK (dry-run)", "mode": "dashboard", "display_mode": "single"}


def settings_dir() -> Path:
    return paths.config_dir()


def seed_dry_run_settings(directory: Path) -> bool:
    target = directory / "settings.json"
    if target.exists():
        return False
    atomic_write_json(target, DRY_RUN_SETTINGS)
    return True


def effective_rpc_methods(eink_daemon) -> frozenset:
    return frozenset(eink_daemon.RPC_METHODS)


def patch_daemon_module(eink_daemon, main) -> None:
    eink_daemon.SERVICE_NAME = paths.SERVICE
    eink_daemon.SERVICE_VERSION = f"{str(main.FW_VERSION).lstrip('V')}+chaotic.{__version__}"
    eink_daemon.RPC_METHODS = set(eink_daemon.RPC_METHODS) | UPSTREAM_EXTRA_RPC | CHAOTIC_RPC
    eink_daemon.CONTROL_STATE_MUTATION_METHODS = frozenset(eink_daemon.CONTROL_STATE_MUTATION_METHODS) | EXTRA_MUTATIONS


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def request_allowed(host: str, origin: str | None, method: str, content_type: str,
                    upload: bool = False, fetch_site: str | None = None) -> tuple[bool, str]:
    """Only local programs and the daemon's own pages may talk to it, never another web page.

    * Host must be a loopback name: blocks DNS rebinding (a site whose name resolves to 127.0.0.1).
    * Origin, when a browser sends one, must be this daemon itself (its album manager page); any
      other site's Origin is refused, WebSocket upgrades included.
    * POST bodies must be application/json, so a foreign page cannot send a "simple" request;
      photo uploads instead carry the custom ``X-Chaotic-Upload`` header, which a foreign page
      cannot send without a CORS preflight that this daemon never grants.
    * ``Sec-Fetch-Site`` (sent by every current browser) must not be cross-site or same-site:
      a foreign page cannot open the album page in a tab or frame, or load its images
      (``<img>`` GETs carry no Origin).  Typed URLs, the album window and local tools send
      ``none`` or no header.
    """
    name = host.rsplit(":", 1)[0] if host and not host.endswith("]") else host
    if name not in LOOPBACK_HOSTS:
        return False, "bad_host"
    if origin is not None and origin not in (f"http://{host}",):
        return False, "browser_origin"
    if (fetch_site or "").lower() in ("cross-site", "same-site"):
        return False, "browser_site"
    if method == "POST" and not upload and not content_type.lower().startswith("application/json"):
        return False, "json_required"
    return True, ""


def _local_request_guard():
    from aiohttp import web

    @web.middleware
    async def guard(request, handler):
        ok, why = request_allowed(request.headers.get("Host", ""), request.headers.get("Origin"),
                                  request.method, request.headers.get("Content-Type", ""),
                                  upload=request.headers.get("X-Chaotic-Upload") == "1",
                                  fetch_site=request.headers.get("Sec-Fetch-Site"))
        if not ok:
            return web.json_response({"ok": False, "error": why}, status=403)
        response = await handler(request)
        if request.path.startswith("/ui/"):          # never inside another site's frame
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Content-Security-Policy"] = PAGE_CSP
        return response
    return guard


WEBUI = Path(__file__).resolve().parent / "webui" / "albums"
PAGE_CSP = ("default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'")
PAD_TEST_ENV = "CHAOTIC_ALBUMS_PAD_TEST"     # =1 lets ?pad= replay buttons (headless UI tests only)
UPLOAD_MAX = 80 << 20


def themed_page(html: str, requested=None) -> str:
    """``<html lang="en">`` -> ``<html lang="en" data-theme="...">``: ?theme= when valid, else the
    ui.theme setting (theme.configured); CSP forbids inline script, so this is how it gets in."""
    from . import theme
    name = requested if requested in theme.THEMES else theme.configured()
    return html.replace("<html lang=\"en\">", f"<html lang=\"en\" data-theme=\"{name}\">", 1)


def add_album_routes(app, core, main) -> None:
    """Photo album manager page + uploads + preview images (local only; see request_allowed)."""
    import asyncio
    import io
    from aiohttp import web
    from . import albums

    app._client_max_size = max(getattr(app, "_client_max_size", 0), UPLOAD_MAX)   # phone photos

    async def page(request):
        name = request.match_info.get("file") or "index.html"
        if name not in ("index.html", "app.js", "style.css"):
            raise web.HTTPNotFound()
        if name == "index.html":     # the theme is in the markup, so the first paint is already right
            requested = request.query.get("theme")

            def render() -> str:     # reads the page and the shared theme file: never on the event loop
                return themed_page((WEBUI / name).read_text(encoding="utf-8"), requested)
            return web.Response(text=await asyncio.to_thread(render), content_type="text/html",
                                headers={"Cache-Control": "no-cache"})
        return web.FileResponse(WEBUI / name, headers={"Cache-Control": "no-cache"})

    def fail(error, status=400):
        return web.json_response({"ok": False, "error": str(error)}, status=status)

    async def upload(request):
        if request.headers.get("X-Chaotic-Upload") != "1":
            return fail("missing upload header", 403)
        album, name = request.query.get("album", ""), request.query.get("name", "photo.jpg")
        try:
            blob = await request.read()
            result = await asyncio.to_thread(albums.add_bytes, album, name, blob)
        except (albums.AlbumError, OSError, ValueError) as error:
            return fail(error)
        return web.json_response({"ok": True, "result": result})

    def _png(image) -> bytes:
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()

    async def image(request):
        kind = request.match_info["kind"]
        album, pid = request.query.get("album", ""), request.query.get("photo", "")

        def work():
            data = albums.load(album)
            photo = albums.find(data, pid)
            if kind == "thumb.jpg":
                src = albums._open(albums.album_dir(album) / photo["file"])
                width = max(64, min(1600, int(request.query.get("w", "900"))))
                src.thumbnail((width, width))
                buf = io.BytesIO()
                src.save(buf, format="JPEG", quality=85)
                return buf.getvalue(), "image/jpeg"
            if kind == "eink.png":
                adjust = json.loads(request.query.get("adjust") or "{}")
                frame = albums.render_eink(album, photo, caption=albums.caption_for(data, photo),
                                           adjust=adjust, fonts=main.F)
                return _png(frame.convert("1")), "image/png"
            if kind == "pixel.png":
                f = albums.album_dir(album) / ".chaotic/pixel" / f"{pid}.png"
                if not f.exists():
                    albums._write_pixel(albums.album_dir(album), photo, None)
                return f.read_bytes(), "image/png"
            raise albums.AlbumError("unknown image kind")
        try:
            body, ctype = await asyncio.to_thread(work)
        except (albums.AlbumError, OSError, ValueError) as error:
            return fail(error, 404)
        return web.Response(body=body, content_type=ctype, headers={"Cache-Control": "no-cache"})

    async def summary(request):
        """For the launcher's Photos tile (status line + cover preview)."""
        def work():
            listed = albums.list_albums()
            photos = sum(a["photos"] for a in listed)
            showing = ""
            if core.cfg.get("active_screen") == "album":
                showing = ((core.cfg.get("screen_options") or {}).get("album") or {}).get("album") or ""
            if not listed:
                text = "No albums yet"
            else:
                text = f"{len(listed)} album{'s' if len(listed) != 1 else ''}  ·  {photos} photo{'s' if photos != 1 else ''}"
                if showing:
                    text += "  ·  on E-Ink"
            return {"status_text": text, "albums": len(listed), "photos": photos, "showing": showing}
        return web.json_response(await asyncio.to_thread(work))

    async def cover(request):
        info = await asyncio.to_thread(albums.list_albums)
        showing = ((core.cfg.get("screen_options") or {}).get("album") or {}).get("album") \
            if core.cfg.get("active_screen") == "album" else ""
        pick = next((a for a in info if a["folder"] == showing and a["cover"]), None) or \
            next((a for a in info if a["cover"]), None)
        if pick is None:
            raise web.HTTPNotFound()

        def render():
            data = albums.load(pick["folder"])
            photo = albums.find(data, pick["cover"])
            src = albums._open(albums.album_dir(pick["folder"]) / photo["file"])
            src.thumbnail((640, 640))
            return _png(src)
        try:
            body = await asyncio.to_thread(render)
        except (albums.AlbumError, OSError, ValueError):
            raise web.HTTPNotFound() from None
        return web.Response(body=body, content_type="image/png", headers={"Cache-Control": "no-cache"})

    async def browse(request):
        try:
            data = await asyncio.to_thread(albums.browse, request.query.get("path") or None)
        except (albums.AlbumError, OSError) as error:
            return fail(error, 404)
        return web.json_response({"ok": True, "result": data})

    async def browse_thumb(request):
        try:
            body = await asyncio.to_thread(albums.browse_thumb, request.query.get("path", ""))
        except (albums.AlbumError, OSError, ValueError) as error:
            return fail(error, 404)
        return web.Response(body=body, content_type="image/jpeg", headers={"Cache-Control": "max-age=300"})

    async def keyboard(request):
        """Gaming Mode has no automatic on-screen keyboard for this window: ask Steam for its own."""
        import shutil
        import subprocess
        opener = shutil.which("steam") or shutil.which("xdg-open")
        if not opener:
            return fail("Steam is not available", 404)
        args = [opener, "-ifrunning", "steam://open/keyboard"] if opener.endswith("steam") else \
            [opener, "steam://open/keyboard"]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return web.json_response({"ok": True})

    async def pad_test(_request):
        return web.json_response({"enabled": os.environ.get(PAD_TEST_ENV) == "1"})

    app.router.add_get("/v1/chaotic/albums/pad-test", pad_test)
    app.router.add_get("/v1/chaotic/albums/browse", browse)
    app.router.add_get("/v1/chaotic/albums/browse-thumb", browse_thumb)
    app.router.add_post("/v1/chaotic/albums/keyboard", keyboard)
    app.router.add_get("/v1/chaotic/albums/summary", summary)
    app.router.add_get("/v1/chaotic/albums/cover.png", cover)
    app.router.add_get("/ui/albums/", page)
    app.router.add_get("/ui/albums/{file}", page)
    app.router.add_post("/v1/chaotic/albums/upload", upload)
    app.router.add_get("/v1/chaotic/albums/{kind}", image)


def build(*, dry_run: bool, panel=None):
    """Bootstrap upstream, build the core and the aiohttp app; returns (app, core, modules)."""
    from . import shim
    directory = settings_dir()
    directory.mkdir(parents=True, exist_ok=True)
    if dry_run:
        seed_dry_run_settings(directory)
    main = shim.bootstrap(directory, dry_run=dry_run)
    import eink_daemon  # noqa: PLC0415 -- vendored upstream module
    from aiohttp import web
    from .agent_bridge import AgentBridge
    from .core import PREVIEW, make_core_class
    from .events import EventLog, record_publish, tee
    from .jobs import JobTable
    from .transport import Transport

    patch_daemon_module(eink_daemon, main)
    Core = make_core_class(main)
    core = Core()
    core._daemon_control_mode = True
    transport = Transport(main, core._on_frame, panel=panel) if panel is not None else None
    core.chaotic_setup(dry_run=dry_run, owner=paths.owner_flag().exists(), transport=transport)
    app = eink_daemon.create_app(core=core, settings_dir=directory)
    app.middlewares.insert(0, _local_request_guard())
    hub = app[eink_daemon.EVENT_HUB_KEY]
    log = EventLog()

    async def dispatch(method: str, args: list, kwargs: dict):
        if method not in eink_daemon.RPC_METHODS or method in JOB_EXCLUDED:
            raise ValueError(f"method not allowed as a job: {method}")
        if method == "get_control_state":
            return await eink_daemon.get_control_state_snapshot(app)
        result = await getattr(core, method)(*args, **kwargs)
        if method in eink_daemon.CONTROL_STATE_MUTATION_METHODS:
            await eink_daemon.publish_control_state(app)
        return result

    jobs = JobTable(dispatch)
    core.jobs, core.events = jobs, log
    core.bridge = AgentBridge(core, config=lambda: core.cfg)

    async def publish_state():
        await eink_daemon.publish_control_state(app)

    core.publish_control_state = publish_state
    # Everything published to WebSocket clients (upstream emits *and* the HTTP handler's
    # control_state_update) also lands in the ring buffer for agents.
    hub.publish = record_publish(hub.publish, log)
    emit = tee(hub.publish, suppressed=lambda: PREVIEW.get() is not None)

    async def emit_and_track(event, payload=None):
        if event == "progress" and PREVIEW.get() is None:
            jobs.set_progress(payload)
        await emit(event, payload)

    shim.set_emitter(emit_and_track)

    async def on_startup(_app):
        jobs.mark_lost_from_previous_run()
        core.bridge.start()

    async def on_cleanup(_app):
        await jobs.shutdown()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    async def chaotic_health(request):
        state = app[eink_daemon.STATE_KEY]
        status = core._build_status() if state.get("ready") else {}
        return web.json_response({
            "ok": True, "service": eink_daemon.SERVICE_NAME, "version": eink_daemon.SERVICE_VERSION,
            "ready": bool(state.get("ready")), "pid": os.getpid(), "settings_dir": str(directory),
            "owner": "chaotic" if paths.owner_flag().exists() else "stock", "dry_run": dry_run,
            "standby": core.standby, "standby_reason": core.standby_reason,
            "connected": bool(status.get("connected")), "connection_state": status.get("connection_state"),
            "last_transfer": core._last_transfer, "badge": core.badge, "health": health.read(),
        })

    async def last_png(request):
        path = paths.last_frame_png()
        if not path.exists():
            return web.json_response({"ok": False, "error": "no frame captured yet"}, status=404)
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})

    async def agent_event(request):
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response({"ok": False, "error": "body must be JSON"}, status=400)
        try:
            result = await dispatch("chaotic_agent_event", [body], {})
        except Exception as error:  # noqa: BLE001
            return web.json_response({"ok": False, "error": f"{type(error).__name__}: {error}"}, status=400)
        return web.json_response({"ok": True, "result": result})

    add_album_routes(app, core, main)
    app.router.add_get("/v1/chaotic/health", chaotic_health)
    app.router.add_get("/v1/chaotic/frame/last.png", last_png)
    app.router.add_post("/v1/chaotic/agent/event", agent_event)
    return app, core, {"main": main, "eink_daemon": eink_daemon, "dispatch": dispatch, "events": log, "jobs": jobs}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chaotic-eink-daemon")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s", stream=sys.stderr)
    dry_run = paths.is_dry_run_env() or bool(config_mod.load().get("dry_run"))
    if dry_run and paths.home_override() is None:
        LOG.error("dry-run needs CHAOTIC_EINK_HOME pointing at a scratch prefix")
        return 2
    port = args.port or paths.daemon_port() if not dry_run else (args.port or int(os.environ.get("CHAOTIC_EINK_PORT") or paths.DRY_RUN_PORT))
    from aiohttp import web
    app, core, _ = build(dry_run=dry_run)
    health.set_section("daemon", {"pid": os.getpid(), "port": port, "dry_run": dry_run,
                                  "owner": core.chaotic_owner, "standby_reason": core.standby_reason})
    LOG.info("Chaotic E-Ink %s on %s:%d (dry_run=%s, owner=%s)", __version__, paths.HOST, port, dry_run, core.chaotic_owner)
    web.run_app(app, host=paths.HOST, port=port, handle_signals=True, print=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
