# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.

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
