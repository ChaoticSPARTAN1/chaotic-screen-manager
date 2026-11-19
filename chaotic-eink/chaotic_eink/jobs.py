# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Daemon job table: run a whitelisted RPC in the background and let callers poll it.

Identical in-flight requests (same method + canonical JSON args) share one job, so an
agent that retries after a timeout can never start a second BLE transfer.  Jobs are
mirrored to ``state/jobs/<id>.json`` so a status query still answers (``lost``) after
a daemon restart.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import paths
from .fsutil import atomic_write_json, read_json

MAX_WAIT = 50.0
KEEP_FINISHED = 200


def canonical_call(method: str, args: list, kwargs: dict) -> str:
    return json.dumps([method, args or [], kwargs or {}], sort_keys=True, separators=(",", ":"), default=str)


class JobTable:
    def __init__(self, dispatch: Callable[[str, list, dict], Awaitable[Any]], *, jobs_dir: Path | None = None):
        self.dispatch = dispatch
        self.jobs_dir = jobs_dir or paths.jobs_dir()
        self.jobs: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._inflight: dict[str, str] = {}

    def mark_lost_from_previous_run(self) -> int:
        count = 0
        if not self.jobs_dir.is_dir():
            return 0
        for path in self.jobs_dir.glob("*.json"):
            data = read_json(path, None)
            if isinstance(data, dict) and data.get("state") == "running" and data.get("kind", "daemon") == "daemon":
                data.update(state="lost", error="daemon restarted while the job was running", finished_at=time.time())
                atomic_write_json(path, data)
                count += 1
        return count

    def _mirror(self, job: dict) -> None:
        public = {k: v for k, v in job.items() if not k.startswith("_")}
        try:
            atomic_write_json(self.jobs_dir / f"{job['job_id']}.json", public)
        except OSError:
            pass

    def start(self, method: str, args: list | None = None, kwargs: dict | None = None) -> dict:
        args, kwargs = list(args or []), dict(kwargs or {})
        key = canonical_call(method, args, kwargs)
        existing = self._inflight.get(key)
        if existing and self.jobs.get(existing, {}).get("state") == "running":
            return {"job_id": existing, "deduplicated": True}
        job_id = uuid.uuid4().hex[:12]
        job = {"job_id": job_id, "kind": "daemon", "method": method, "args": args, "kwargs": kwargs,
               "state": "running", "result": None, "error": None, "progress": None,
               "started_at": time.time(), "finished_at": None}
        self.jobs[job_id] = job
        self._inflight[key] = job_id
        self._mirror(job)
        self._tasks[job_id] = asyncio.get_running_loop().create_task(self._run(job, key))
        self._prune()
        return {"job_id": job_id, "deduplicated": False}

    async def _run(self, job: dict, key: str) -> None:
        try:
            job["result"] = await self.dispatch(job["method"], job["args"], job["kwargs"])
            job["state"] = "done"
        except asyncio.CancelledError:
            job.update(state="error", error="cancelled")
            raise
        except Exception as error:  # noqa: BLE001 -- reported to the caller
            job.update(state="error", error=f"{type(error).__name__}: {error}")
        finally:
            job["finished_at"] = time.time()
            if self._inflight.get(key) == job["job_id"]:
                self._inflight.pop(key, None)
            self._tasks.pop(job["job_id"], None)
            self._mirror(job)

    def set_progress(self, value: Any) -> None:
        for job in self.jobs.values():
            if job["state"] == "running":
                job["progress"] = value

    async def status(self, job_id: str, wait_sec: float = 0.0) -> dict:
        wait_sec = max(0.0, min(float(wait_sec or 0), MAX_WAIT))
        job = self.jobs.get(job_id)
        if job is None:
            mirrored = read_json(self.jobs_dir / f"{job_id}.json", None)
            if mirrored is None:
                raise KeyError(f"unknown job {job_id}")
            return mirrored
        task = self._tasks.get(job_id)
        if task is not None and wait_sec > 0:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=wait_sec)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001 -- state carries the error
                pass
        return {k: v for k, v in job.items() if not k.startswith("_")}

    def _prune(self) -> None:
        finished = [j for j in self.jobs.values() if j["state"] != "running"]
        for job in sorted(finished, key=lambda j: j["started_at"])[:-KEEP_FINISHED]:
            self.jobs.pop(job["job_id"], None)

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
