# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Chaotic screen registry.  A screen is one module in this package exposing::

    ID = "note"; TITLE = "Note"
    REFRESH_SECONDS = None          # None = render once; otherwise an int >= 60
    OPTIONS = {"title": {"type": "string", "default": ""}}
    HIDDEN = False                  # optional: hidden from listings (test screens)
    def render(ctx) -> PIL.Image.Image   # 648x480, any mode

``ctx`` carries ``main`` (upstream module: fonts ``F``/``FR``, drawing helpers),
``core``, ``options`` (validated, defaults applied), ``now`` and ``data`` (reserved for
the later provider layer; always ``{}`` today).  ``render`` must not block or start
threads.  Adding a widget = adding one file here; it then appears in
``chaotic_list_screens``, ``chaotic-eink screens list``, MCP ``eink_list_screens`` and
the Chaotic menu automatically.
"""
from __future__ import annotations

import importlib
import os
import pkgutil
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

TYPES = {"string": str, "int": int, "bool": bool, "number": (int, float)}


class ScreenError(ValueError):
    pass


@dataclass
class Context:
    main: Any
    core: Any
    options: dict
    now: datetime
    data: dict = field(default_factory=dict)


def _modules():
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{__name__}.{info.name}")
        if hasattr(module, "ID") and hasattr(module, "render"):
            yield module


def registry(*, include_hidden: bool | None = None) -> dict[str, Any]:
    if include_hidden is None:
        include_hidden = os.environ.get("CHAOTIC_EINK_TEST", "") == "1"
    return {m.ID: m for m in sorted(_modules(), key=lambda m: m.ID)
            if include_hidden or not getattr(m, "HIDDEN", False)}


def get(screen_id: str):
    screens = registry(include_hidden=True)
    if screen_id not in screens:
        raise ScreenError(f"unknown screen {screen_id!r}; known: {', '.join(sorted(registry()))}")
    module = screens[screen_id]
    if getattr(module, "HIDDEN", False) and os.environ.get("CHAOTIC_EINK_TEST", "") != "1":
        raise ScreenError(f"unknown screen {screen_id!r}")
    return module


def validate_options(module, options: dict | None) -> dict:
    options = dict(options or {})
    schema = getattr(module, "OPTIONS", {}) or {}
    unknown = sorted(set(options) - set(schema))
    if unknown:
        raise ScreenError(f"{module.ID}: unknown option(s) {', '.join(unknown)}")
    out = {}
    for key, spec in schema.items():
        value = options.get(key, spec.get("default"))
        expected = TYPES.get(spec.get("type", "string"), str)
        if value is not None and not isinstance(value, expected):
            raise ScreenError(f"{module.ID}.{key}: expected {spec.get('type', 'string')}")
        if spec.get("required") and value in (None, ""):
            raise ScreenError(f"{module.ID}.{key} is required")
        out[key] = value
    return out


def listing() -> list[dict]:
    return [{"id": m.ID, "title": m.TITLE, "refresh_seconds": getattr(m, "REFRESH_SECONDS", None),
             "options": getattr(m, "OPTIONS", {})} for m in registry().values()]


def refresh_seconds(screen_id: str):
    try:
        value = getattr(get(screen_id), "REFRESH_SECONDS", None)
    except ScreenError:
        return None
    return int(value) if value else None
