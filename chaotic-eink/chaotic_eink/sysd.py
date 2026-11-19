# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The one place Chaotic runs ``systemctl --user`` (stdlib only).

Scratch-mode guard: a process started with a scratch prefix
(``CHAOTIC_EINK_HOME``) or in dry-run mode (``CHAOTIC_EINK_DRY_RUN=1``) must never
change the state of the *real* user manager -- stopping the stock JSAUX unit from a
test or a dry-run MCP session would break the live panel.  Read-only verbs
(``show``, ``cat``, ``is-active`` ...) always run.  State-changing verbs are refused
with ``RealSystemdRefused`` unless one of these holds:

* neither scratch nor dry-run mode is set (the normal installed case);
* ``CHAOTIC_EINK_ALLOW_REAL_SYSTEMD=1`` (or ``--allow-real-systemd`` on the CLI);
* the ``systemctl`` found on ``PATH`` is not a system binary (a test fake).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from . import paths

READ_ONLY_VERBS = frozenset({"show", "cat", "status", "is-active", "is-enabled", "is-failed", "is-system-running",
                             "list-units", "list-unit-files", "list-timers", "list-dependencies", "show-environment",
                             "get-default"})
SYSTEM_DIRS = ("/usr/", "/bin/", "/sbin/", "/lib/")
ALLOW_ENV = "CHAOTIC_EINK_ALLOW_REAL_SYSTEMD"


class RealSystemdRefused(RuntimeError):
    """A state-changing systemctl call was refused in scratch / dry-run mode."""


def scratch_mode() -> str:
    """Why this process is in scratch mode ("" when it is not)."""
    reasons = []
    if paths.home_override() is not None:
        reasons.append(f"CHAOTIC_EINK_HOME={paths.home_override()}")
    if paths.is_dry_run_env():
        reasons.append("CHAOTIC_EINK_DRY_RUN=1")
    return ", ".join(reasons)


def _env() -> dict:
    env = dict(os.environ)
    paths.repair_session_env(env)
    return env


def resolved_systemctl(env: dict | None = None) -> str | None:
    found = shutil.which("systemctl", path=(env or os.environ).get("PATH"))
    return str(Path(found).resolve()) if found else None


def is_system_binary(path: str | None) -> bool:
    return bool(path) and path.startswith(SYSTEM_DIRS)


def check_allowed(args: tuple[str, ...], env: dict | None = None) -> None:
    verb = next((a for a in args if not a.startswith("-")), "")
    if verb in READ_ONLY_VERBS:
        return
    reason = scratch_mode()
    if not reason or (env or os.environ).get(ALLOW_ENV, "").strip() == "1":
        return
    if not is_system_binary(resolved_systemctl(env)):
        return  # a fake systemctl on PATH (tests) cannot touch the real manager
    raise RealSystemdRefused(
        f"refused `systemctl --user {' '.join(args)}`: scratch/dry-run mode ({reason}) must not change real "
        f"user units; set {ALLOW_ENV}=1 or pass --allow-real-systemd to override")


def systemctl(*args: str, check: bool = False, timeout: float = 60) -> subprocess.CompletedProcess:
    env = _env()
    check_allowed(args, env)
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout,
                          env=env, check=check)
