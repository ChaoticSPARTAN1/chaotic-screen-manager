# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""HTTP API on 127.0.0.1 only: ops, status, preview, SSE events, streamed uploads, the web UI.

Safety: loopback bind; Host must be 127.0.0.1:<port> or localhost:<port> (blocks DNS
rebinding); POST/PUT need no Origin or our own origin (blocks cross-site requests from
browsers); ``Sec-Fetch-Site: cross-site|same-site`` is refused on every request, so another
web page cannot open the UI in a frame or tab, load its images or drive it (typed URLs and the
app window send ``none``, the UI's own requests ``same-origin``, native clients no header);
``/ui/`` responses carry ``X-Frame-Options: DENY`` and a CSP with ``frame-ancestors 'none'``;
POST needs application/json; body limits 1 MB (24 MB for ops that take data_base64); uploads
are streamed to disk in 64 KB blocks (at most 100 MB) and never held in memory.

``admin`` ops (they change which code or executable runs) also need the per-boot admin token
in ``X-Chaotic-Token``; see core/admin_token.py for the design and who can read the token.
"""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..core import admin_token, log
from ..core.registry import OpError
from ..gfx.canvas import Canvas
from ..gfx.png import encode_png

LOG = log.get("http")
UI_DIR = Path(__file__).resolve().parents[1] / "ui" / "web"
UPLOAD_LIMIT = 100 << 20
FIXED_GET = ("/health", "/v1/status", "/v1/ops", "/v1/preview.png", "/v1/events", "/v1/pad-test")
PAD_TEST_ENV = "CHAOTIC_PIXEL_PAD_TEST"   # =1 lets the UI replay ?pad= buttons (headless screenshots/tests only)
UI_CSP = ("default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
          "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Handler(BaseHTTPRequestHandler):
    server_version = "chaotic-pixel"
    protocol_version = "HTTP/1.1"
    app = None  # set by serve()

    def log_message(self, fmt, *args):  # quiet; errors are logged explicitly
        pass

    # ---- helpers ----------------------------------------------------------------------
    def _json(self, code: int, body: dict) -> None:
        data = json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _bytes(self, code: int, data: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _allowed_host(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _allowed_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self.server.server_address[1]
        return origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def _guard(self, write: bool) -> bool:
        if not self._allowed_host():
            self._json(403, {"ok": False, "error": "bad_host", "message": "Host must be 127.0.0.1 or localhost"})
            return False
        if write and not self._allowed_origin():
            self._json(403, {"ok": False, "error": "bad_origin", "message": "cross-origin requests are refused"})
            return False
        if (self.headers.get("Sec-Fetch-Site") or "").strip().lower() in ("cross-site", "same-site"):
            if write:
                self.close_connection = True
            self._json(403, {"ok": False, "error": "bad_fetch_site",
                             "message": "requests started by another web site are refused"})
            return False
        return True

    def _admin_ok(self) -> bool:
        return admin_token.matches(getattr(self.app, "admin_token", None), self.headers.get(admin_token.HEADER))

    # ---- GET ---------------------------------------------------------------------------------
    def do_GET(self):  # noqa: N802
        if not self._guard(False):
            return
        url = urlparse(self.path)
        app = self.app
        try:
            if url.path == "/health":
                return self._json(200, {"ok": True, "version": app.version})
            if url.path == "/v1/status":
                return self._json(200, {"ok": True, **app.status()})
            if url.path == "/v1/ops":
                return self._json(200, {"ok": True, "ops": [o.describe() for o in app.registry]})
            if url.path == "/v1/preview.png":
                q = parse_qs(url.query)
                scale = max(1, min(16, int((q.get("scale") or ["8"])[0])))
                frame = int((q.get("frame") or ["0"])[0])
                content = app.hw.current
                canvas = content.frames[min(frame, len(content.frames) - 1)] if content else Canvas()
                return self._bytes(200, encode_png(canvas, scale), "image/png")
            if url.path == "/v1/events":
                return self._sse()
            if url.path == "/v1/pad-test":
                return self._json(200, {"ok": True, "enabled": os.environ.get(PAD_TEST_ENV) == "1"})
            if url.path in ("/", "/ui"):
                self.send_response(302)
                self.send_header("Location", "/ui/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if url.path.startswith("/ui/"):
                return self._static(url.path[4:] or "index.html")
            return self._json(404, {"ok": False, "error": "not_found", "message": url.path})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            LOG.error("GET %s failed: %s", url.path, exc)
            return self._json(500, {"ok": False, "error": "internal", "message": str(exc)})

    def _static(self, rel: str) -> None:
        target = (UI_DIR / rel).resolve()
        if UI_DIR.resolve() not in target.parents and target != UI_DIR.resolve():
            return self._json(404, {"ok": False, "error": "not_found"})
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return self._json(404, {"ok": False, "error": "not_found", "message": rel})
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "text/javascript"
        self._bytes(200, target.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith("text") else ""),
                    {"X-Frame-Options": "DENY", "Content-Security-Policy": UI_CSP,
                     "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})

    def _sse(self) -> None:
        app = self.app
        q = app.events.subscribe()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while not app._stop.is_set():
                try:
                    ev = q.get(timeout=15)
                    data = json.dumps(ev, default=str)
                    self.wfile.write(f"event: {ev['type']}\ndata: {data}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            app.events.unsubscribe(q)

    # ---- POST /v1/op/<name> -------------------------------------------------------------------
    def do_POST(self):  # noqa: N802
        if not self._guard(True):
            return
        url = urlparse(self.path)
        if not url.path.startswith("/v1/op/"):
            return self._json(404, {"ok": False, "error": "not_found", "message": url.path})
        name = url.path[len("/v1/op/"):]
        app = self.app
        try:
            op = app.registry.get(name)
        except OpError as exc:
            self._drain()
            return self._json(404, exc.as_dict())
        if op.admin and not self._admin_ok():
            self._drain()
            return self._json(403, {"ok": False, "error": "admin_token_required",
                                    "message": f"{op.name} changes which program runs, so over HTTP it needs the "
                                               f"{admin_token.HEADER} header",
                                    "hint": f"run it with the chaotic-pixel CLI (or the MCP server), which reads the "
                                            f"token from {admin_token.token_path(app.paths)}"})
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        length = int(self.headers.get("Content-Length") or 0)
        if length and ctype != "application/json":
            self._drain()
            return self._json(415, {"ok": False, "error": "bad_content_type", "message": "use application/json"})
        if length > op.body_limit:
            self._drain()
            return self._json(413, {"ok": False, "error": "too_large",
                                    "message": f"body over {op.body_limit} bytes; pass a path or use PUT /v1/upload/<name>"})
        try:
            params = json.loads(self.rfile.read(length).decode() or "{}") if length else {}
            if not isinstance(params, dict):
                raise ValueError("body must be a JSON object")
        except ValueError as exc:
            return self._json(400, {"ok": False, "error": "bad_json", "message": str(exc)})
        try:
            result = app.registry.call(app, op.name, params)
            return self._json(200, result)
        except OpError as exc:
            return self._json(400, exc.as_dict())
        except Exception as exc:
            LOG.error("op %s failed: %s\n%s", op.name, exc, traceback.format_exc())
            return self._json(500, {"ok": False, "error": "internal", "message": f"{type(exc).__name__}: {exc}"})

    def _drain(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        remaining = min(length, UPLOAD_LIMIT)
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
        self.close_connection = True

    # ---- PUT /v1/upload/<name> -------------------------------------------------------------------
    def do_PUT(self):  # noqa: N802
        if not self._guard(True):
            return
        url = urlparse(self.path)
        if not url.path.startswith("/v1/upload/"):
            return self._json(404, {"ok": False, "error": "not_found"})
        length = int(self.headers.get("Content-Length") or -1)
        if length < 0:
            return self._json(411, {"ok": False, "error": "length_required"})
        if length > UPLOAD_LIMIT:
            self.close_connection = True
            return self._json(413, {"ok": False, "error": "too_large", "message": "uploads are limited to 100 MB"})
        dest = self.app.assets.new_upload_path(url.path[len("/v1/upload/"):])
        remaining = length
        with open(dest, "wb") as f:
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if remaining:
            dest.unlink(missing_ok=True)
            return self._json(400, {"ok": False, "error": "short_body"})
        return self._json(200, {"ok": True, "path": str(dest), "bytes": length,
                                "next": "asset_import path=<this path> (the file is consumed)"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(app, host: str = "127.0.0.1", port: int | None = None) -> Server:
    handler = type("BoundHandler", (Handler,), {"app": app})
    app.admin_token = admin_token.create(app.paths)   # per boot; see core/admin_token.py
    srv = Server((host, port if port is not None else app.paths.port), handler)
    t = threading.Thread(target=srv.serve_forever, name="http", daemon=True)
    t.start()
    LOG.info("HTTP on http://%s:%s", host, srv.server_address[1])
    return srv
