# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Shared test helpers: put src/ on sys.path, scratch homes, small fakes."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

FIXTURES = ROOT / "tests" / "fixtures"


# AF_UNIX paths are limited to 107 bytes; a long $TMPDIR (a test runner's scratch prefix) breaks bind().
# Socket tests nest up to ~45 bytes below their temp dir, so a $TMPDIR longer than this moves them.
LONG_TMPDIR = 40


def mkdtemp(testcase, prefix: str = "cp-test-", short: bool = False) -> Path:
    """A temp dir removed when ``testcase`` finishes (pass or fail).

    ``short``: for tests that bind AF_UNIX sockets inside it.  When $TMPDIR is long the dir goes to
    /tmp (or /dev/shm) instead, so the socket paths stay under the kernel limit."""
    base = None
    if short and len(tempfile.gettempdir()) > LONG_TMPDIR:
        base = next((d for d in ("/tmp", "/dev/shm") if os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK)), None)
    tmp = Path(tempfile.mkdtemp(prefix=prefix, dir=base))
    testcase.addCleanup(shutil.rmtree, tmp, True)
    return tmp


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


def user_manager_reachable() -> bool:
    """The user's systemd manager answers (never inside tools/hermetic/run.sh's sandbox, where a
    transient unit would run in the real session, outside the test's network namespace)."""
    if os.environ.get("CHAOTIC_TEST_SANDBOX") or not have("systemctl"):
        return False
    try:
        return subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True,
                              timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@contextlib.contextmanager
def scratch_env(**extra):
    """A temp HOME + CHAOTIC_PIXEL_HOME; restores os.environ afterwards."""
    tmp = tempfile.mkdtemp(prefix="cp-test-")
    saved = dict(os.environ)
    try:
        home = Path(tmp) / "home"
        home.mkdir()
        os.environ["HOME"] = str(home)
        os.environ["CHAOTIC_PIXEL_HOME"] = str(Path(tmp) / "cp")
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("CODEX_HOME", None)
        os.environ["CHAOTIC_PIXEL_NO_NETWORK"] = "1"
        for k, v in extra.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        yield Path(tmp)
    finally:
        os.environ.clear()
        os.environ.update(saved)
        shutil.rmtree(tmp, ignore_errors=True)
