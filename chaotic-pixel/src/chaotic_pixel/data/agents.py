# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Agent state store fed by Claude Code / Codex hooks, plus the hook-event mapping tables.

Design rule: agent activity is shown as a small badge only; the chosen screen stays up.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

STATES = ("idle", "working", "needs_input", "done", "error")
EXPIRY_S = 30 * 60

# idle_prompt is NOT here: Claude sends it ~60 s after every finished turn ("waiting for your
# next message"); treating it as needs_input left a permanent amber badge.  Same rule as
# chaotic-eink's agent bridge (global consistency across both panels).
CLAUDE_NEEDS_INPUT = {"permission_prompt", "elicitation_dialog", "elicitation_url_dialog",
                      "agent_needs_input", "worker_permission_prompt"}

CLAUDE_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Notification",
                 "PermissionRequest", "StopFailure", "Stop", "SubagentStop", "SessionEnd")
CODEX_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop",
                "SubagentStart", "SubagentStop", "Interrupt", "SessionEnd")

_COMMON = {
    "SessionStart": "idle", "UserPromptSubmit": "working", "PreToolUse": "working", "PostToolUse": "working",
    "PermissionRequest": "needs_input", "Stop": "done", "SubagentStop": "working", "SessionEnd": "end",
}
_CODEX_EXTRA = {"SubagentStart": "working", "Interrupt": "idle"}


def map_hook(source: str, payload: dict) -> dict | None:
    """Map a hook stdin payload to an ``agent_event`` call, or None for 'no state change'."""
    if "turn_id" in payload:
        source = "codex"   # backstop: turn_id is a Codex-only field
    event = str(payload.get("hook_event_name") or payload.get("event") or "")
    state: str | None
    if source == "claude" and event == "Notification":
        nt = payload.get("notification_type") or ""
        if nt in CLAUDE_NEEDS_INPUT:
            state = "needs_input"
        elif nt == "agent_completed":
            state = "done"
        else:
            return None
    elif source == "claude" and event == "StopFailure":
        state = "error"
    elif source == "codex" and event in _CODEX_EXTRA:
        state = _CODEX_EXTRA[event]
    else:
        state = _COMMON.get(event)
    if payload.get("error") and state not in ("end",):
        state = "error"
    if state is None:
        return None
    out = {"source": source, "event": event, "session_id": str(payload.get("session_id") or "default"),
           "state": state}
    if payload.get("tool_name"):
        out["tool"] = str(payload["tool_name"])[:64]
    if payload.get("cwd"):
        out["title"] = str(payload["cwd"]).rstrip("/").rsplit("/", 1)[-1][:64]
    return out


@dataclass
class Session:
    source: str
    session_id: str
    state: str
    updated: float
    since: float
    title: str = ""
    tool: str = ""
    detail: str = ""


@dataclass
class AgentStore:
    clock: callable = time.time
    sessions: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def event(self, source: str, event: str, session_id: str = "default", state: str | None = None,
              title: str = "", detail: str = "", tool: str = "") -> dict:
        now = self.clock()
        key = (source, session_id or "default")
        with self.lock:
            if state == "end" or event == "SessionEnd":
                self.sessions.pop(key, None)
                return {"removed": True}
            if state is None:
                mapped = map_hook(source, {"hook_event_name": event})
                state = mapped["state"] if mapped else None
            if state not in STATES:
                raise ValueError(f"unknown state {state!r}")
            s = self.sessions.get(key)
            if s is None:
                s = Session(source, key[1], state, now, now)
                self.sessions[key] = s
            if s.state != state:
                s.since = now
            s.state, s.updated = state, now
            if title:
                s.title = title
            if tool:
                s.tool = tool
            if detail:
                s.detail = detail
            return {"source": source, "session_id": key[1], "state": state}

    def expire(self) -> None:
        now = self.clock()
        with self.lock:
            for k in [k for k, s in self.sessions.items() if now - s.updated > EXPIRY_S]:
                del self.sessions[k]

    def clear(self, source: str | None = None, session_id: str | None = None) -> int:
        with self.lock:
            keys = [k for k in self.sessions if (source is None or k[0] == source)
                    and (session_id is None or k[1] == session_id)]
            for k in keys:
                del self.sessions[k]
            return len(keys)

    def by_source(self) -> dict:
        self.expire()
        out: dict = {}
        with self.lock:
            for s in self.sessions.values():
                out.setdefault(s.source, []).append({"session_id": s.session_id, "state": s.state,
                                                     "title": s.title, "tool": s.tool, "detail": s.detail,
                                                     "updated": s.updated, "since": s.since})
        return out

    def badge(self, done_s: float = 8.0, error_s: float = 15.0) -> dict | None:
        """The single most important agent state to badge right now (or None)."""
        self.expire()
        now = self.clock()
        prio = {"needs_input": 4, "error": 3, "working": 2, "done": 1}
        best = None
        with self.lock:
            for s in self.sessions.values():
                if s.state == "done" and now - s.since > done_s:
                    continue
                if s.state == "error" and now - s.since > error_s:
                    continue
                p = prio.get(s.state)
                if p is None:
                    continue
                if best is None or (p, s.updated) > (best[0], best[1].updated):
                    best = (p, s)
        if best is None:
            return None
        s = best[1]
        return {"state": s.state, "source": s.source}
