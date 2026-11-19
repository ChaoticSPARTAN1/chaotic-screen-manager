# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Operation definitions. Importing a module registers its ops in ``core.registry.REGISTRY``."""

from __future__ import annotations

import base64

_LOADED = False


def load_all():
    global _LOADED
    if not _LOADED:
        from . import agents, assets, content, data, device, screens, service, shared, timers  # noqa: F401
        _LOADED = True
    from ..core.registry import REGISTRY
    return REGISTRY


def png_result(png: bytes, **extra) -> dict:
    return {"png_base64": base64.b64encode(png).decode(), "mime": "image/png", **extra}
