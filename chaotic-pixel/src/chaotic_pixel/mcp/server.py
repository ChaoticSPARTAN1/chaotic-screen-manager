# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""MCP server on stdio: newline-delimited JSON-RPC 2.0, standard library only.

Every registry op is a tool with the same name and schema. Tool calls are HTTP requests to
the daemon; ``local`` ops run in this process so they work with the daemon down (e.g.
``service action=start``, ``doctor``); ``admin`` ops sent to the daemon carry the per-boot admin
token (core/admin_token.py). stdout carries protocol messages only; logs go to stderr.
"""

from __future__ import annotations

import json
import sys
import threading

from .. import __version__
from ..api.client import DaemonUnreachable, call
from ..core import admin_token
from ..core.registry import LocalContext, OpError
from ..core.spawn import Runner
from ..ops import load_all
from ..paths import Paths

SUPPORTED = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
LATEST = SUPPORTED[-1]
CALL_TIMEOUT_S = 45.0

INSTRUCTIONS = (
    "Chaotic Pixel drives the JSAUX PIXEL 64x54 RGB LED faceplate. Start with get_status and list_screens. "
    "set_screen switches screens; show_text / notify / draw / show_media push content; get_preview returns a PNG of "
    "what the panel shows. Prefer file paths over base64 for media. Operations that change things outside the "
    "panel (takeover, handback, register, hooks, steam shortcut, uninstall) require confirm: true; most of them "
    "also accept dry_run: true to preview the change.")


def tool_list(registry) -> list[dict]:
    tools = []
    for op in registry:
        schema = dict(op.params)
        schema.setdefault("type", "object")
        tools.append({"name": op.name, "description": op.description, "inputSchema": schema,
                      "annotations": op.annotations()})
    return tools


class McpServer:
    def __init__(self, registry=None, paths: Paths | None = None, out=None, runner=None) -> None:
        self.registry = registry or load_all()
        self.paths = paths or Paths.from_env()
        self.out = out or sys.stdout
        self.runner = runner or Runner()
        self.initialized = False
        self.version = LATEST
        self._write_lock = threading.Lock()
        self._cancelled: set = set()
        self._threads: list[threading.Thread] = []

    # ---- io --------------------------------------------------------------------------------
    def send(self, msg: dict) -> None:
        data = json.dumps(msg, ensure_ascii=False, default=str)
        with self._write_lock:
            self.out.write(data + "\n")
            self.out.flush()

    def reply(self, mid, result=None, error=None) -> None:
        if mid in self._cancelled:
            self._cancelled.discard(mid)
            return
        msg = {"jsonrpc": "2.0", "id": mid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        self.send(msg)

    # ---- dispatch ------------------------------------------------------------------------------
    def handle_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            msg = json.loads(line)
        except ValueError:
            self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            return
        if isinstance(msg, list):   # batches (2025-03-26) are handled one by one
            for m in msg:
                self.handle(m)
            return
        self.handle(msg)

    def handle(self, msg) -> None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}})
            return
        method = msg.get("method")
        mid = msg.get("id")
        is_request = "id" in msg
        if not is_request:   # notifications never get a reply
            if method == "notifications/initialized":
                self.initialized = True
            elif method == "notifications/cancelled":
                rid = (msg.get("params") or {}).get("requestId")
                if rid is not None:
                    self._cancelled.add(rid)
            return
        if method == "ping":
            return self.reply(mid, {})
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion")
            self.version = requested if requested in SUPPORTED else LATEST
            self.initialized = True
            return self.reply(mid, {"protocolVersion": self.version,
                                    "capabilities": {"tools": {"listChanged": False}},
                                    "serverInfo": {"name": "chaotic-pixel", "version": __version__},
                                    "instructions": INSTRUCTIONS})
        if not self.initialized:
            return self.reply(mid, error={"code": -32002, "message": "server not initialized"})
        if method == "tools/list":
            return self.reply(mid, {"tools": tool_list(self.registry)})
        if method == "tools/call":
            t = threading.Thread(target=self._call, args=(mid, msg.get("params") or {}), daemon=True)
            self._threads.append(t)
            t.start()
            return
        self.reply(mid, error={"code": -32601, "message": f"method not found: {method}"})

    def _call(self, mid, params: dict) -> None:
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            op = self.registry.get(str(name))
        except OpError as exc:
            return self.reply(mid, error={"code": -32602, "message": exc.message})
        if not isinstance(args, dict):
            return self.reply(mid, error={"code": -32602, "message": "arguments must be an object"})
        try:
            if op.local:
                res = self.registry.call(LocalContext(self.paths, self.runner), op.name, args)
            else:
                res = call(self.paths.base_url, op.name, args, timeout=CALL_TIMEOUT_S,
                           token=admin_token.read(self.paths) if op.admin else None)
        except OpError as exc:
            res = exc.as_dict()
        except DaemonUnreachable as exc:
            res = {"ok": False, "error": "daemon_unreachable", "message": str(exc),
                   "hint": "start it with the tool `service` {action: start}, or run `chaotic-pixel doctor`"}
        except Exception as exc:  # never crash the server
            res = {"ok": False, "error": "internal", "message": f"{type(exc).__name__}: {exc}"}
        self.reply(mid, self.to_content(res))

    @staticmethod
    def to_content(res: dict) -> dict:
        content = []
        res = dict(res)
        png = res.pop("png_base64", None)
        content.append({"type": "text", "text": json.dumps(res, ensure_ascii=False, default=str)})
        if png:
            content.append({"type": "image", "mimeType": "image/png", "data": png})
        return {"content": content, "isError": not res.get("ok", True)}

    def serve(self, inp=None) -> int:
        inp = inp or sys.stdin
        for line in inp:
            self.handle_line(line)
        for t in self._threads:
            t.join(CALL_TIMEOUT_S + 5)
        return 0


def main() -> int:
    return McpServer().serve()
