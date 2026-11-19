# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""``chaotic-eink`` MCP server: stdlib JSON-RPC 2.0 over stdio (newline-delimited).

Logs go to stderr only.  Each ``tools/call`` runs on a worker thread (pool of 8) and
stdout writes are serialized, so ``ping``, ``tools/list`` and other calls are answered
while a long call runs.  ``notifications/cancelled`` drops the pending response (jobs
keep running in the daemon and stay queryable).  The tool table lives in
``mcp_tools.py``.
"""
from __future__ import annotations

import json
import logging
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TextIO

from . import __version__, paths
from .mcp_tools import TOOLS, Ctx, ToolError, call, render_content

SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2025-06-18"
LOG = logging.getLogger("chaotic-eink.mcp")
INSTRUCTIONS = ("Controls the JSAUX E-Ink faceplate through the Chaotic E-Ink daemon. Long operations return "
                "{pending, job_id}; continue with eink_wait. eink_preview renders without touching the panel. "
                "Agent activity shows as a small badge on the current screen (no takeover). Never uninstall, "
                "stop or disable Decky Loader.")


class Server:
    def __init__(self, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout, *, ctx: Ctx | None = None,
                 workers: int = 8):
        self.stdin, self.stdout = stdin, stdout
        self.ctx = ctx or Ctx()
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mcp-tool")
        self.write_lock = threading.Lock()
        self.cancelled: set = set()
        self.cancel_lock = threading.Lock()

    def send(self, message: dict) -> None:
        line = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        with self.write_lock:
            self.stdout.write(line + "\n")
            self.stdout.flush()

    def reply(self, request_id: Any, result: Any = None, error: dict | None = None) -> None:
        with self.cancel_lock:
            if request_id in self.cancelled:
                self.cancelled.discard(request_id)
                return
        message: dict = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result
        self.send(message)

    def handle(self, message: dict) -> None:
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
            self.reply(request_id, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                                    "serverInfo": {"name": paths.MCP_SERVER_NAME, "version": __version__},
                                    "instructions": INSTRUCTIONS})
        elif method == "ping":
            self.reply(request_id, {})
        elif method == "tools/list":
            self.reply(request_id, {"tools": [tool.definition() for tool in TOOLS.values()]})
        elif method == "tools/call":
            self.pool.submit(self._call, request_id, params)
        elif method == "notifications/cancelled":
            with self.cancel_lock:
                self.cancelled.add(params.get("requestId"))
        elif method and method.startswith("notifications/"):
            return
        elif request_id is not None:
            self.reply(request_id, error={"code": -32601, "message": f"method not found: {method}"})

    def _call(self, request_id: Any, params: dict) -> None:
        name = params.get("name", "")
        try:
            result = call(name, params.get("arguments") or {}, self.ctx)
            self.reply(request_id, {"content": render_content(result), "isError": False})
        except ToolError as error:
            self.reply(request_id, {"content": [{"type": "text", "text": str(error)}], "isError": True})
        except (KeyError, ValueError, TypeError) as error:
            self.reply(request_id, {"content": [{"type": "text", "text": f"bad arguments for {name}: {error}"}],
                                    "isError": True})
        except Exception as error:  # noqa: BLE001 -- never kill the server
            LOG.exception("tool %s failed", name)
            self.reply(request_id, {"content": [{"type": "text", "text": f"{type(error).__name__}: {error}"}],
                                    "isError": True})

    def serve(self) -> int:
        for line in self.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            batch = message if isinstance(message, list) else [message]
            for item in batch:
                if isinstance(item, dict):
                    self.handle(item)
        self.pool.shutdown(wait=True)
        return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="chaotic-eink-mcp: %(message)s")
    paths.repair_session_env()
    return Server().serve()


if __name__ == "__main__":
    raise SystemExit(main())
