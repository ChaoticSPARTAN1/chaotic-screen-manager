# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Data provider base class and the environment providers run in.

A provider is polled on its own thread at ``poll_interval_s`` (0 = event driven /
push). ``snapshot()`` returns the last value plus ``age_s``, ``ok`` and ``error``.
Screens name the providers they need; the registry starts a provider for its
first consumer and stops it 30 s after the last one leaves.
"""

from __future__ import annotations

import json
import os
import ssl
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

CA_FILES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/cert.pem",
            "/etc/ca-certificates/extracted/tls-ca-bundle.pem")


class NetworkDisabled(RuntimeError):
    pass


def ssl_context() -> ssl.SSLContext:
    for path in CA_FILES:
        if os.path.exists(path):
            return ssl.create_default_context(cafile=path)
    return ssl.create_default_context()


def http_get_json(url: str, params: dict | None = None, headers: dict | None = None, timeout: float = 15.0):
    if os.environ.get("CHAOTIC_PIXEL_NO_NETWORK"):
        raise NetworkDisabled(f"network disabled (CHAOTIC_PIXEL_NO_NETWORK): {url}")
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    from ..api.client import open_bytes   # closes HTTPError too; HttpStatusError keeps .code
    req = urllib.request.Request(url, headers=headers or {})
    return json.loads(open_bytes(req, timeout, 4 << 20, context=ssl_context()).decode())


@dataclass
class ProviderEnv:
    paths: object
    runner: object
    settings: Callable[[], dict]
    http_get_json: Callable = http_get_json
    now: Callable[[], float] = time.time
    events: object = None
    app: object = None   # the daemon, for providers that read app state (timers, steam override)


class Provider:
    id: str = ""
    description: str = ""
    poll_interval_s: float = 0.0
    snapshot_schema: dict = {}
    pushable: bool = False

    def __init__(self) -> None:
        self.env: ProviderEnv | None = None
        self._value: dict | None = None
        self._updated: float | None = None
        self._error: str | None = None
        self._lock = threading.Lock()

    # lifecycle -------------------------------------------------------------------------
    def start(self, env: ProviderEnv) -> None:
        self.env = env

    def stop(self) -> None:
        pass

    def poll(self) -> dict | None:
        """Compute a fresh value (provider thread). Return None to keep the old one."""
        return None

    # value -------------------------------------------------------------------------------
    def publish(self, value: dict) -> None:
        with self._lock:
            self._value = value
            self._updated = time.time()
            self._error = None

    def fail(self, error: str) -> None:
        with self._lock:
            self._error = error

    def refresh(self) -> None:
        try:
            v = self.poll()
            if v is not None:
                self.publish(v)
        except Exception as exc:
            self.fail(f"{type(exc).__name__}: {exc}")

    def value(self) -> dict:
        with self._lock:
            return dict(self._value or {})

    def snapshot(self) -> dict:
        with self._lock:
            age = None if self._updated is None else round(time.time() - self._updated, 2)
            return {"id": self.id, "value": dict(self._value or {}), "age_s": age,
                    "ok": self._error is None and self._value is not None, "error": self._error}

    def push(self, data: dict) -> None:
        if not self.pushable:
            raise ValueError(f"provider {self.id} does not accept pushed data")
        merged = self.value()
        merged.update(data)
        self.publish(merged)


@dataclass
class _Slot:
    provider: Provider
    consumers: set = field(default_factory=set)
    thread: threading.Thread | None = None
    stop_evt: threading.Event = field(default_factory=threading.Event)
    running: bool = False
    idle_since: float | None = None
    wake: threading.Event = field(default_factory=threading.Event)
