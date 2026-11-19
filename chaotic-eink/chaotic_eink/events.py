# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""In-daemon event ring buffer with long-poll (``chaotic_events``), fed by a tee in front
of upstream's WebSocket hub so agents that cannot hold a WebSocket see the same events."""
from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from typing import Any, Awaitable, Callable, Optional

MAX_WAIT = 45.0


def _json_safe(payload: Any) -> Any:
    try:
        json.dumps(payload)
        return payload
    except (TypeError, ValueError):
        return json.loads(json.dumps(payload, default=str))


class EventLog:
    def __init__(self, size: int = 500):
        self._items: deque = deque(maxlen=size)
        self.seq = 0
        self._waiters: set[asyncio.Future] = set()

    def append(self, event: str, payload: Any = None) -> int:
        self.seq += 1
        self._items.append({"seq": self.seq, "ts": time.time(), "event": event, "payload": _json_safe(payload)})
        for waiter in tuple(self._waiters):
            if not waiter.done():
                waiter.set_result(None)
        return self.seq

    def since(self, since_seq: int = 0, limit: int = 200) -> list[dict]:
        limit = max(1, min(int(limit or 200), 500))
        return [item for item in self._items if item["seq"] > since_seq][:limit]

    async def wait(self, since_seq: int = 0, wait_sec: float = 0.0, limit: int = 200) -> dict:
        wait_sec = max(0.0, min(float(wait_sec or 0), MAX_WAIT))
        deadline = time.monotonic() + wait_sec
        while True:
            items = self.since(since_seq, limit)
            remaining = deadline - time.monotonic()
            if items or remaining <= 0:
                oldest = self._items[0]["seq"] if self._items else self.seq + 1
                return {"events": items, "last_seq": self.seq, "truncated": since_seq + 1 < oldest and since_seq > 0}
            waiter = asyncio.get_running_loop().create_future()
            self._waiters.add(waiter)
            try:
                await asyncio.wait_for(waiter, timeout=remaining)
            except asyncio.TimeoutError:
                pass
            finally:
                self._waiters.discard(waiter)


def record_publish(publish: Callable[[str, Any], Awaitable[None]], log: EventLog) -> Callable[[str, Any], Awaitable[None]]:
    """Wrap the WebSocket hub's ``publish`` so every event also lands in the ring buffer."""

    async def recorded(event: str, payload: Any = None) -> None:
        log.append(event, payload)
        await publish(event, payload)

    return recorded


def tee(publish: Callable[[str, Any], Awaitable[None]],
        suppressed: Optional[Callable[[], bool]] = None) -> Callable[[str, Any], Awaitable[None]]:
    """``decky.emit`` replacement: drop events raised during a preview, forward the rest."""

    async def emit(event: str, payload: Any = None) -> None:
        if suppressed is not None and suppressed():
            return
        await publish(event, payload)

    return emit
