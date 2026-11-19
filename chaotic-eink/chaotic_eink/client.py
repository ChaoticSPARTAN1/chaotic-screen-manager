# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Stdlib HTTP client for the daemon (used by the CLI, the MCP server, the menu, hooks)."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from . import paths


class DaemonUnavailable(RuntimeError):
    """The daemon could not be reached at all."""


class RpcError(RuntimeError):
    """The daemon answered with ``ok: false``."""


class Client:
    def __init__(self, base_url: str | None = None, timeout: float = 15.0):
        self.base_url = (base_url or paths.daemon_url()).rstrip("/")
        self.timeout = timeout

    def _request(self, path: str, body: Any = None, *, timeout: float | None = None) -> bytes:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base_url + path, data=data, method="POST" if data is not None else "GET",
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:  # noqa: S310 loopback
                return response.read()
        except urllib.error.HTTPError as error:
            payload = error.read()
            try:
                message = json.loads(payload).get("error") or payload.decode(errors="replace")
            except ValueError:
                message = payload.decode(errors="replace")
            raise RpcError(f"HTTP {error.code}: {message}") from error
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as error:
            raise DaemonUnavailable(f"daemon not reachable at {self.base_url}: {getattr(error, 'reason', error)}") from error

    def rpc(self, method: str, *args: Any, timeout: float | None = None, **kwargs: Any) -> Any:
        raw = self._request(f"/v1/rpc/{method}", {"args": list(args), "kwargs": kwargs}, timeout=timeout)
        reply = json.loads(raw)
        if not reply.get("ok"):
            raise RpcError(reply.get("error") or f"{method} failed")
        return reply.get("result")

    def get_json(self, path: str, *, timeout: float | None = None) -> Any:
        return json.loads(self._request(path, timeout=timeout))

    def get_bytes(self, path: str, *, timeout: float | None = None) -> bytes:
        return self._request(path, timeout=timeout)

    def post_json(self, path: str, body: Any, *, timeout: float | None = None) -> Any:
        return json.loads(self._request(path, body, timeout=timeout))

    def health(self, timeout: float = 3.0) -> dict:
        return self.get_json("/v1/chaotic/health", timeout=timeout)

    def reachable(self) -> bool:
        try:
            self.health(timeout=1.5)
            return True
        except (DaemonUnavailable, RpcError, ValueError):
            return False

    def run_job(self, method: str, args: list | None = None, kwargs: dict | None = None, *,
                wait_sec: float = 45.0, poll: float = 45.0) -> dict:
        """Start a daemon job and wait up to ``wait_sec``; returns the job record (maybe running)."""
        job = self.rpc("chaotic_job_start", method, args or [], kwargs or {})
        deadline = time.monotonic() + max(0.0, wait_sec)
        while True:
            remaining = deadline - time.monotonic()
            status = self.rpc("chaotic_job_status", job["job_id"], max(0.0, min(poll, remaining)),
                              timeout=min(poll, max(remaining, 0)) + 15)
            if status.get("state") != "running" or remaining <= 0:
                status["deduplicated"] = job.get("deduplicated", False)
                return status
