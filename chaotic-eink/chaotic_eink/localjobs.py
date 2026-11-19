# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Local jobs: long CLI commands run as transient systemd units.

Used for work that must survive the MCP process or either daemon (handoff, doctor
--fix, prefetches, upstream check/stage, Steam shortcut).  The unit runs the
*absolute* wrapper path, because under Codex's whitelisted environment ``~/.local/bin``
may not be on ``PATH``.  The subcommand mirrors progress and its result to
``state/jobs/<id>.json`` through ``JobReporter``; a per-subcommand lock file
deduplicates identical jobs that are still running.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from . import paths
from .fsutil import atomic_write_json, read_json, try_lock


class LocalJobError(RuntimeError):
    pass


def job_file(job_id: str) -> Path:
    return paths.jobs_dir() / f"{job_id}.json"


def _key(argv: list[str]) -> str:
    return "-".join(a for a in argv[:2] if not a.startswith("-")) or "job"


def _lock_path(key: str) -> Path:
    return paths.jobs_dir() / f".{key}.lock"


def running_job(key: str) -> Optional[str]:
    fd = try_lock(_lock_path(key))
    if fd is not None:
        os.close(fd)
        return None
    current = read_json(paths.jobs_dir() / f".{key}.current", {}) or {}
    return current.get("job_id")


def start(argv: list[str], *, job_id: str | None = None) -> dict:
    """Start ``chaotic-eink <argv…> --job-id <id>`` as a transient user unit."""
    key = _key(argv)
    existing = running_job(key)
    if existing:
        return {"job_id": existing, "deduplicated": True, "kind": "local"}
    job_id = job_id or uuid.uuid4().hex[:12]
    wrapper = str(paths.wrapper_path("chaotic-eink"))
    record = {"job_id": job_id, "kind": "local", "argv": argv, "state": "running", "progress": "queued",
              "result": None, "error": None, "started_at": time.time(), "finished_at": None,
              "unit": f"chaotic-eink-job-{job_id}"}
    atomic_write_json(job_file(job_id), record)
    systemd_run = shutil.which("systemd-run")
    if not systemd_run:
        record.update(state="error", error="systemd-run not found", finished_at=time.time())
        atomic_write_json(job_file(job_id), record)
        raise LocalJobError("systemd-run not found")
    env = dict(os.environ)
    paths.repair_session_env(env)
    command = [systemd_run, "--user", "--unit", record["unit"], "--collect", "--quiet"]
    home = paths.home_override()
    if home:
        command += [f"--setenv=CHAOTIC_EINK_HOME={home}"]
    for name in ("CHAOTIC_EINK_DRY_RUN", "CHAOTIC_EINK_ALLOW_REAL_SYSTEMD"):  # keep the scratch guard intact
        if os.environ.get(name, "").strip():
            command += [f"--setenv={name}={os.environ[name].strip()}"]
    command += [wrapper, *argv, "--job-id", job_id]
    proc = subprocess.run(command, capture_output=True, text=True, timeout=30, env=env)
    if proc.returncode != 0:
        record.update(state="error", error=f"systemd-run failed: {proc.stderr.strip() or proc.returncode}",
                      finished_at=time.time())
        atomic_write_json(job_file(job_id), record)
        raise LocalJobError(record["error"])
    return {"job_id": job_id, "deduplicated": False, "kind": "local", "command": command}


def status(job_id: str) -> dict:
    data = read_json(job_file(job_id), None)
    if data is None:
        raise KeyError(f"unknown job {job_id}")
    return data


def wait(job_id: str, wait_sec: float, poll: float = 0.5) -> dict:
    deadline = time.monotonic() + max(0.0, wait_sec)
    while True:
        data = status(job_id)
        if data.get("state") != "running" or time.monotonic() >= deadline:
            return data
        time.sleep(poll)


class JobReporter:
    """Context manager used by a subcommand started with ``--job-id``."""

    def __init__(self, job_id: Optional[str], argv: list[str]):
        self.job_id = job_id
        self.argv = argv
        self.key = _key(argv)
        self._fd: Optional[int] = None

    def __enter__(self) -> "JobReporter":
        if not self.job_id:
            return self
        self._fd = try_lock(_lock_path(self.key))
        atomic_write_json(paths.jobs_dir() / f".{self.key}.current", {"job_id": self.job_id})
        record = read_json(job_file(self.job_id), {}) or {}
        record.update(job_id=self.job_id, kind="local", argv=self.argv, state="running",
                      started_at=record.get("started_at") or time.time(), pid=os.getpid())
        atomic_write_json(job_file(self.job_id), record)
        return self

    def progress(self, message: str) -> None:
        if self.job_id:
            record = read_json(job_file(self.job_id), {}) or {}
            record["progress"] = message
            atomic_write_json(job_file(self.job_id), record)

    def finish(self, result: Any = None, error: Optional[str] = None) -> None:
        if not self.job_id:
            return
        record = read_json(job_file(self.job_id), {}) or {}
        record.update(state="error" if error else "done", result=result, error=error, finished_at=time.time())
        atomic_write_json(job_file(self.job_id), record)

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self.job_id:
            record = read_json(job_file(self.job_id), {}) or {}
            if record.get("state") == "running":
                self.finish(None, f"{exc_type.__name__}: {exc}" if exc_type else "exited without a result")
            if self._fd is not None:
                os.close(self._fd)
        return False


def as_text(record: dict) -> str:
    return json.dumps(record, indent=1, default=str)
