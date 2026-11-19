# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Read-only status + preview images from the two Chaotic daemons (localhost HTTP, short timeouts).

Nothing here sends anything to a panel: E-Ink's ``frame/last.png`` is the frame the daemon
already sent, and Pixel's ``preview.png`` is a render of its current frame.
"""
from __future__ import annotations

import json
import urllib.request

EINK_URL = "http://127.0.0.1:39162"
PIXEL_URL = "http://127.0.0.1:39152"
TIMEOUT = 1.5


def get(url: str, timeout: float = TIMEOUT) -> bytes | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:   # noqa: S310 -- built-in localhost URLs or the user's own drop-ins
            return resp.read()
    except (OSError, ValueError):
        return None


def get_json(url: str) -> dict | None:
    raw = get(url)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _badge_text(badge) -> str:
    if not isinstance(badge, dict):
        return ""
    state = str(badge.get("state") or "").lower()
    who = badge.get("provider") or badge.get("source") or ""
    who = {"claude": "Claude", "codex": "Codex"}.get(str(who).lower(), str(who))
    words = {"working": "working", "needs_input": "needs you", "waiting": "needs you", "done": "done",
             "error": "error"}
    if state in words and who:
        return f"{who} {words[state]}"
    return ""


def describe_eink(health: dict | None) -> tuple[str, str]:
    """(status line, level) where level is ok / warn / off."""
    if health is None:
        return "Service not running", "off"
    if health.get("owner") not in (None, "chaotic"):
        return "JSAUX app has the panel", "warn"
    if health.get("standby"):
        return "Standby" + (f": {health['standby_reason']}" if health.get("standby_reason") else ""), "warn"
    if not health.get("connected"):
        return "Panel not connected", "warn"
    extra = _badge_text(health.get("badge"))
    return "Connected" + (f"  ·  {extra}" if extra else ""), "ok"


def describe_pixel(status: dict | None) -> tuple[str, str]:
    if status is None:
        return "Service not running", "off"
    if status.get("owner") not in (None, "chaotic"):
        return "JSAUX app has the panel", "warn"
    if not status.get("connected"):
        return "Not plugged in", "warn"
    if status.get("sleeping") or status.get("power") is False:
        return "Screen off", "warn"
    screen = str(status.get("screen") or "").replace("_", " ").title()
    view = status.get("view") if isinstance(status.get("view"), dict) else {}
    extra = _badge_text(view.get("badge"))
    parts = ["Connected"] + [p for p in (screen, extra) if p]
    return "  ·  ".join(parts), "ok"


def describe_generic(data: dict | None) -> tuple[str, str]:
    """A drop-in screen's status JSON: ``connected``, ``owner`` and an optional ``status_text``."""
    if data is None:
        return "Service not running", "off"
    if data.get("owner") not in (None, "chaotic"):
        return "Another app has the screen", "warn"
    if data.get("connected") is False:
        return "Not connected", "warn"
    text = str(data.get("status_text") or "Connected")
    return text, "ok"


def describe(kind: str, data: dict | None, *, has_url: bool = True) -> tuple[str, str]:
    if not has_url:
        return "Ready", "ok"
    return {"eink": describe_eink, "pixel": describe_pixel}.get(kind, describe_generic)(data)
