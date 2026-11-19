# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""In-process event bus feeding SSE (/v1/events) and the ``wait_event`` op."""

from __future__ import annotations

import itertools
import queue
import threading
import time


class EventBus:
    def __init__(self, history: int = 200) -> None:
        self._lock = threading.Lock()
        self._subs: list[queue.Queue] = []
        self._ids = itertools.count(1)
        self._history: list[dict] = []
        self._max = history

    def publish(self, type_: str, data: dict | None = None) -> dict:
        ev = {"id": next(self._ids), "type": type_, "time": time.time(), "data": data or {}}
        with self._lock:
            self._history.append(ev)
            del self._history[: -self._max]
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(ev)
            except queue.Full:
                pass
        return ev

    def subscribe(self, maxsize: int = 256) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def recent(self, n: int = 50) -> list[dict]:
        with self._lock:
            return list(self._history[-n:])

    def wait(self, types: list[str] | None, timeout: float) -> dict | None:
        q = self.subscribe()
        try:
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                try:
                    ev = q.get(timeout=left)
                except queue.Empty:
                    return None
                if not types or ev["type"] in types:
                    return ev
        finally:
            self.unsubscribe(q)
