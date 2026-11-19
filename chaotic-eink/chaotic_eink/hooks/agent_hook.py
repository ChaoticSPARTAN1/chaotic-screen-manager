# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""``chaotic-eink hook claude|codex``: hook JSON on stdin -> the daemon's agent bridge.

Prints nothing and always exits 0 within ~300 ms, so a missing or slow daemon can never
block or alter an agent.  Only the fields the bridge needs are forwarded; tool input is
forwarded for task tools only (never file contents or commands).
"""
from __future__ import annotations

import json
import sys
import urllib.request

from .. import paths

TASK_TOOLS = {"TodoWrite", "TaskCreate", "TaskUpdate"}
FIELDS = ("session_id", "hook_event_name", "tool_name", "notification_type", "cwd", "transcript_path",
          "permission_mode", "stop_hook_active", "reason", "source", "model", "turn_id")
TIMEOUT = 0.3


def build_event(provider: str, payload: dict) -> dict:
    event = {"provider": provider}
    for key in FIELDS:
        if key in payload:
            event[key] = payload[key]
    if payload.get("tool_name") in TASK_TOOLS and isinstance(payload.get("tool_input"), dict):
        event["tool_input"] = payload["tool_input"]
    if "hook_event_name" not in event and payload.get("event"):
        event["hook_event_name"] = payload["event"]
    if payload.get("prompt") is not None:
        event["prompt"] = str(payload["prompt"])[:200]
    return event


def main(argv: list[str]) -> int:
    provider = (argv[0] if argv else "claude").lower()
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return 0
        body = json.dumps(build_event(provider, payload)).encode()
        request = urllib.request.Request(paths.daemon_url() + "/v1/chaotic/agent/event", data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=TIMEOUT):  # noqa: S310 loopback
            pass
    except Exception:  # noqa: BLE001 -- a hook must never fail its agent
        pass
    return 0
