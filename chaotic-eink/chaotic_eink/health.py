# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""``health.json``: the authoritative attention channel.

Every role can raise or clear attention items; writes are serialized with a lock file
and are atomic, so the menu, CLI, MCP server, launcher and daemon never clobber each
other.  Shape::

    {"ok": bool, "updated_at": float,
     "attention": [{"code", "message", "since", "severity"}],
     "sections": {"runtime": {...}, "daemon": {...}, "menu": {...}, ...}}
"""
from __future__ import annotations

import time
from typing import Any

from . import paths
from .fsutil import atomic_write_json, file_lock, read_json

ERROR = "error"
WARNING = "warning"
INFO = "info"


def _lock_path():
    return paths.state_dir() / ".health.lock"


def read() -> dict:
    data = read_json(paths.health_file(), {}) or {}
    data.setdefault("attention", [])
    data.setdefault("sections", {})
    data.setdefault("ok", not any(a.get("severity") == ERROR for a in data["attention"]))
    return data


def _mutate(fn) -> dict:
    with file_lock(_lock_path(), timeout=10):
        data = read()
        fn(data)
        data["ok"] = not any(item.get("severity") == ERROR for item in data["attention"])
        data["updated_at"] = time.time()
        atomic_write_json(paths.health_file(), data)
        return data


def raise_attention(code: str, message: str, severity: str = WARNING) -> bool:
    """Add (or update the message of) an attention item.  Returns True when it is new."""
    created = {"value": False}

    def apply(data: dict) -> None:
        for item in data["attention"]:
            if item.get("code") == code:
                item["message"] = message
                item["severity"] = severity
                return
        data["attention"].append({"code": code, "message": message, "since": time.time(), "severity": severity})
        created["value"] = True

    _mutate(apply)
    return created["value"]


def clear_attention(code: str | None = None, *, prefix: str | None = None) -> None:
    def apply(data: dict) -> None:
        data["attention"] = [
            item for item in data["attention"]
            if not ((code is not None and item.get("code") == code)
                    or (prefix is not None and str(item.get("code", "")).startswith(prefix)))
        ]

    _mutate(apply)


def set_section(name: str, values: dict[str, Any]) -> None:
    def apply(data: dict) -> None:
        data["sections"][name] = {**values, "updated_at": time.time()}

    _mutate(apply)


def attention_codes() -> list[str]:
    return [item.get("code", "") for item in read()["attention"]]
