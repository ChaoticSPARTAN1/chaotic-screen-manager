# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Test package.

Every temp file of a test run (this process and every subprocess it spawns through ``TMPDIR``)
lands in one per-run directory that is removed when the run exits, so a crashed or interrupted
test cannot leave scratch prefixes behind (/tmp is RAM on the Steam Machine).
Set ``CHAOTIC_PIXEL_KEEP_TEST_TMP=1`` to keep it for debugging.
"""

# Before any test module is imported: a private HOME (no real logins) and the network guard.
import importlib.util as _ilu
import pathlib as _pl
import sys as _sys

_GUARD = _pl.Path(__file__).resolve().parents[2] / "tools" / "hermetic" / "guard.py"
hermetic = _sys.modules.get("chaotic_hermetic_guard")
if hermetic is None:
    _spec = _ilu.spec_from_file_location("chaotic_hermetic_guard", _GUARD)
    hermetic = _ilu.module_from_spec(_spec)
    _sys.modules["chaotic_hermetic_guard"] = hermetic
    _spec.loader.exec_module(hermetic)
hermetic.activate()

import atexit
import os
import shutil
import tempfile

_RUN_TMP = tempfile.mkdtemp(prefix="cp-testrun-")
os.environ["TMPDIR"] = _RUN_TMP
tempfile.tempdir = _RUN_TMP


@atexit.register
def _remove_run_tmp() -> None:
    if not os.environ.get("CHAOTIC_PIXEL_KEEP_TEST_TMP"):
        shutil.rmtree(_RUN_TMP, ignore_errors=True)
