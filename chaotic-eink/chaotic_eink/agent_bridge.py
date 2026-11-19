# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Agent bridge: Claude Code / Codex hook events -> a small status badge (design rule:
badge only; the chosen screen stays up).

Per ``(provider, session_id)`` a record tracks state, tools and tasks.  The aggregate
badge is ``needs_input`` > ``working`` > ``done`` > none.  Only these change the badge:

* prompt (``UserPromptSubmit``) or tool activity of a live session -> working
* permission request / permission or elicitation notification     -> needs_input
* ``Stop``                                                          -> done (for ``done_badge_sec``)
* ``StopFailure``                                                   -> needs_input (a failed turn needs you)
* Codex ``Interrupt``, ``idle_prompt`` without a ``Stop``, ``SessionEnd``, idle timeout -> cleared

``idle_prompt`` after a ``Stop`` changes nothing (Claude sends it ~60 s after every turn);
tool events from background subagents during the post-``Stop`` quiet period are counted
but do not turn the badge back to working.  The full agent screen (module 7) stays a
selectable screen and is fed the aggregated snapshot.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any, Callable, Optional

WORKING, NEEDS_INPUT, DONE = "working", "needs_input", "done"
IDLE = "idle"
PRIORITY = {NEEDS_INPUT: 3, WORKING: 2, DONE: 1}
AGENT_NAMES = {"claude": "Claude Code", "codex": "Codex"}
PERMISSION_NOTIFICATIONS = {"permission_prompt", "elicitation_dialog"}
TASK_TOOLS = {"TodoWrite", "TaskCreate", "TaskUpdate"}


@dataclass
class Session:
    provider: str
    session_id: str
    title: str = ""
    state: str = IDLE
    started_at: float = 0.0
    last_event_at: float = 0.0
    state_since: float = 0.0
    stopped_at: Optional[float] = None
    quiet_until: float = 0.0
    failed: bool = False
    current_tool: str = ""
    tool_counts: dict = field(default_factory=dict)
    failures: int = 0
    tasks: dict = field(default_factory=dict)  # id -> {label, state}
    result: str = ""


class AgentBridge:
    def __init__(self, core, *, config: Callable[[], dict], clock: Callable[[], float] = time.time):
        self.core = core
        self.config = config
        self.clock = clock
        self.sessions: dict[tuple[str, str], Session] = {}
        self.forwarded: Optional[dict] = None
        self.events_seen = {"claude": 0, "codex": 0}
        self.last_event_at: dict[str, float] = {}
        self._task: Optional[asyncio.Task] = None
        self._display_signature = None
        self._display_updated_at = 0.0

    # -- configuration --------------------------------------------------------------
    def _agent_cfg(self) -> dict:
        return (self.config() or {}).get("agent", {})

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._ticker())

    def shutdown(self) -> None:
        if self._task is not None:
            self._task.cancel()

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(15)
            with contextlib.suppress(Exception):
                await self.publish()

    def reset(self) -> None:
        self.sessions.clear()
        self._display_signature = None

    # -- event handling ---------------------------------------------------------------
    async def handle(self, event: dict) -> dict:
        if not isinstance(event, dict):
            raise ValueError("event must be an object")
        provider = str(event.get("provider") or "claude").lower()
        name = str(event.get("hook_event_name") or event.get("event") or "")
        session_id = str(event.get("session_id") or event.get("sessionId") or "default")
        now = self.clock()
        self.events_seen[provider] = self.events_seen.get(provider, 0) + 1
        self.last_event_at[provider] = now
        key = (provider, session_id)
        if name == "SessionEnd":
            self.sessions.pop(key, None)
            return await self.publish()
        session = self.sessions.get(key)
        if session is None:
            session = Session(provider, session_id, started_at=now, state_since=now)
            self.sessions[key] = session
        session.last_event_at = now
        cwd = event.get("cwd")
        if cwd and not session.title:
            session.title = PurePath(str(cwd)).name
        self._apply(session, name, event, now)
        return await self.publish()

    def _set(self, session: Session, state: str, now: float) -> None:
        if session.state != state:
            session.state = state
            session.state_since = now

    def _in_quiet(self, session: Session, now: float) -> bool:
        return session.state == DONE and now < session.quiet_until

    def _apply(self, session: Session, name: str, event: dict, now: float) -> None:
        tool = str(event.get("tool_name") or "")
        if name == "UserPromptSubmit":
            session.quiet_until = 0.0
            session.failed = False
            session.result = ""
            session.stopped_at = None
            if self._agent_cfg().get("show_prompt_excerpt") and event.get("prompt"):
                session.title = str(event["prompt"])[:60]
            self._set(session, WORKING, now)
        elif name == "PreToolUse":
            session.tool_counts[tool] = session.tool_counts.get(tool, 0) + 1
            session.current_tool = tool
            self._parse_tasks(session, tool, event.get("tool_input"))
            if not self._in_quiet(session, now):
                self._set(session, WORKING, now)
        elif name in ("PostToolUse", "PostToolUseFailure"):
            if name == "PostToolUseFailure":
                session.failures += 1
            if session.state == NEEDS_INPUT and not session.failed:
                self._set(session, WORKING, now)
        elif name == "PermissionRequest" or (
                name == "Notification" and event.get("notification_type") in PERMISSION_NOTIFICATIONS):
            session.quiet_until = 0.0
            self._set(session, NEEDS_INPUT, now)
        elif name == "Notification" and event.get("notification_type") == "idle_prompt":
            if session.state in (WORKING, NEEDS_INPUT) and not session.failed:
                session.result = "interrupted"
                self._set(session, IDLE, now)        # turn ended without a Stop
        elif name == "Stop":
            session.stopped_at = now
            session.result = "success"
            session.failed = False
            session.current_tool = ""
            session.quiet_until = now + float(self._agent_cfg().get("post_stop_quiet_sec", 120))
            self._set(session, DONE, now)
        elif name == "StopFailure":
            session.stopped_at = now
            session.result = "failed"
            session.failed = True
            self._set(session, NEEDS_INPUT, now)
        elif name == "Interrupt":
            session.result = "interrupted"
            session.current_tool = ""
            self._set(session, IDLE, now)
        # SessionStart, SubagentStart/Stop, PreCompact … register or are ignored.

    @staticmethod
    def _parse_tasks(session: Session, tool: str, tool_input: Any) -> None:
        if tool not in TASK_TOOLS or not isinstance(tool_input, dict):
            return
        if tool == "TodoWrite" and isinstance(tool_input.get("todos"), list):
            session.tasks = {str(i): {"label": str(t.get("content") or t.get("activeForm") or "")[:80],
                                      "state": str(t.get("status") or "pending")}
                             for i, t in enumerate(tool_input["todos"]) if isinstance(t, dict)}
            return
        task_id = str(tool_input.get("taskId") or tool_input.get("id") or len(session.tasks))
        entry = session.tasks.setdefault(task_id, {"label": "", "state": "pending"})
        if tool_input.get("subject"):
            entry["label"] = str(tool_input["subject"])[:80]
        if tool_input.get("status"):
            entry["state"] = str(tool_input["status"])

    # -- expiry, aggregation, publishing ----------------------------------------------
    def expire(self, now: float) -> None:
        cfg = self._agent_cfg()
        idle_timeout = float(cfg.get("idle_timeout_sec", 900))
        done_for = float(cfg.get("done_badge_sec", 300))
        for key, session in list(self.sessions.items()):
            if session.state in (WORKING, NEEDS_INPUT) and now - session.last_event_at >= idle_timeout:
                session.result = session.result or "timed out"
                self._set(session, IDLE, now)
            elif session.state == DONE and now - session.state_since >= done_for:
                self._set(session, IDLE, now)
            if session.state == IDLE and now - session.last_event_at >= 4 * idle_timeout:
                self.sessions.pop(key, None)

    def badge(self) -> tuple[Optional[str], str]:
        best: Optional[Session] = None
        for session in self.sessions.values():
            if session.state not in PRIORITY:
                continue
            if best is None or (PRIORITY[session.state], session.state_since) > (PRIORITY[best.state], best.state_since):
                best = session
        if best is None:
            return None, ""
        return best.state, best.provider

    def display_session(self) -> Optional[Session]:
        live = [s for s in self.sessions.values() if s.state in (WORKING, NEEDS_INPUT)]
        pool = live or list(self.sessions.values())
        return max(pool, key=lambda s: s.last_event_at) if pool else None

    def snapshot(self, now: float) -> dict:
        session = self.display_session()
        if session is None:
            return {"state": "idle", "agentName": "AI Agent"}
        upstream_state = {WORKING: "calling_tool" if session.current_tool else "running",
                          NEEDS_INPUT: "failed" if session.failed else "waiting_permission",
                          DONE: "success", IDLE: "idle"}[session.state]
        elapsed = int(max(0, (session.stopped_at or now) - session.started_at))
        tools = dict(sorted(session.tool_counts.items(), key=lambda kv: -kv[1])[:6])
        show_tools = self._agent_cfg().get("show_tool_names", True)
        display = {
            "provider": session.provider if session.provider == "codex" else "",
            "agentName": AGENT_NAMES.get(session.provider, session.provider.title()),
            "state": upstream_state, "currentTool": session.current_tool if show_tools else "",
            "taskTitle": session.title, "taskId": session.session_id,
            "tasks": [{"label": t["label"], "state": t["state"]} for t in list(session.tasks.values())[:6]],
            "recentToolCalls": tools if show_tools else {},
            "session": f"{elapsed // 3600:02d}:{elapsed // 60 % 60:02d}:{elapsed % 60:02d}",
            "result": session.result,
        }
        signature = tuple(sorted((k, repr(v)) for k, v in display.items() if k != "session"))
        if signature != self._display_signature:
            self._display_signature = signature
            self._display_updated_at = now
        display["updatedAt"] = self._display_updated_at
        return display

    async def publish(self) -> dict:
        now = self.clock()
        self.expire(now)
        state, provider = self.badge()
        snapshot = self.snapshot(now)
        changed = self.forwarded is None or {k: v for k, v in snapshot.items() if k != "session"} != {
            k: v for k, v in self.forwarded.items() if k != "session"}
        if changed:
            await self.core.set_agent_status(dict(snapshot))
            self.forwarded = snapshot
            if self.core.agent_screen_selected():
                self.core.request_frame_update("agent screen")
        self.core.set_badge(state, AGENT_NAMES.get(provider, provider).split()[0] if provider else "")
        return {"badge": state, "provider": provider, "snapshot": snapshot}

    def state(self) -> dict:
        now = self.clock()
        state, provider = self.badge()
        return {
            "badge": state, "provider": provider, "forwarded": self.forwarded,
            "events_seen": dict(self.events_seen), "last_event_at": dict(self.last_event_at),
            "sessions": [{"provider": s.provider, "session_id": s.session_id, "state": s.state,
                          "title": s.title, "current_tool": s.current_tool, "tools": dict(s.tool_counts),
                          "failures": s.failures, "result": s.result, "age_sec": round(now - s.last_event_at, 1)}
                         for s in self.sessions.values()],
        }
