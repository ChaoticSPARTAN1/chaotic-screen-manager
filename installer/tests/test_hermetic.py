# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The suite runs with a private HOME and cannot reach the network (tools/hermetic/guard.py)."""
from . import hermetic


class Hermetic(hermetic.GuardChecks):
    pass
