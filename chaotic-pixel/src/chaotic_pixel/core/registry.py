# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The one operation registry. HTTP, CLI, MCP and the web UI are all generated from it.

An op handler is ``handler(ctx, params) -> dict``. ``ctx`` is the running daemon
(:class:`chaotic_pixel.core.daemon.App`) for ordinary ops, or a
:class:`LocalContext` for ``local`` ops, which must work while the daemon is down
(they only need ``ctx.paths`` and ``ctx.run``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .schema import SchemaError, validate


class OpError(Exception):
    """An expected failure: returned to the caller as ``{ok: false, error, message}``."""

    def __init__(self, error: str, message: str = "", hint: str = "", **extra) -> None:
        super().__init__(message or error)
        self.error = error
        self.message = message or error
        self.hint = hint
        self.extra = extra

    def as_dict(self) -> dict:
        d = {"ok": False, "error": self.error, "message": self.message}
        if self.hint:
            d["hint"] = self.hint
        d.update(self.extra)
        return d


@dataclass(frozen=True)
class Op:
    name: str
    description: str
    params: dict
    handler: Callable
    read_only: bool = False
    hardware: bool = False
    guarded: bool = False        # needs confirm: true
    destructive: bool = False
    open_world: bool = False
    local: bool = False          # runs in the calling process; works with the daemon down
    admin: bool = False          # changes which code runs: over HTTP needs the admin token (core/admin_token.py)
    idempotent: bool = False
    image: bool = False          # result carries a PNG under "png_base64"
    timeout_s: float = 45.0
    body_limit: int = 1 << 20

    def annotations(self) -> dict:
        return {
            "title": self.name.replace("_", " "),
            "readOnlyHint": self.read_only,
            "destructiveHint": self.destructive,
            "idempotentHint": self.idempotent,
            "openWorldHint": self.open_world,
        }

    def check(self, params: dict | None) -> dict:
        p = validate(self.params, params or {})
        if self.guarded and p.get("confirm") is not True and not p.get("dry_run"):
            raise OpError("confirm_required", f"{self.name} needs confirm: true",
                          hint=f"call {self.name} again with confirm: true once you are sure")
        return p

    def describe(self) -> dict:
        flags = [f for f in ("read_only", "hardware", "guarded", "destructive", "open_world", "local", "admin",
                             "idempotent")
                 if getattr(self, f)]
        return {"name": self.name, "description": self.description, "params": self.params, "flags": flags}


@dataclass
class Registry:
    ops: dict[str, Op] = field(default_factory=dict)

    def add(self, op: Op) -> Op:
        if op.name in self.ops:
            raise ValueError(f"duplicate op {op.name}")
        if op.guarded and "confirm" not in op.params.get("properties", {}):
            raise ValueError(f"guarded op {op.name} lacks a confirm parameter")
        self.ops[op.name] = op
        return op

    def get(self, name: str) -> Op:
        key = name.replace("-", "_")
        op = self.ops.get(key)
        if op is None:
            raise OpError("unknown_op", f"no operation named {name!r}", hint="GET /v1/ops lists them")
        return op

    def __contains__(self, name: str) -> bool:
        return name.replace("-", "_") in self.ops

    def __iter__(self):
        return iter(sorted(self.ops.values(), key=lambda o: o.name))

    def call(self, ctx, name: str, params: dict | None = None) -> dict:
        op = self.get(name)
        try:
            p = op.check(params)
        except SchemaError as exc:
            raise OpError("invalid_params", str(exc), hint=f"see the schema of {op.name} in GET /v1/ops") from None
        result = op.handler(ctx, p)
        if result is None:
            result = {}
        if "ok" not in result:
            result = {"ok": True, **result}
        return result


REGISTRY = Registry()


def op(name: str, description: str, params: dict | None = None, **flags):
    """Decorator registering a handler in the global registry."""
    from .schema import obj

    def wrap(fn):
        REGISTRY.add(Op(name=name, description=description, params=params or obj(), handler=fn, **flags))
        return fn

    return wrap


# CLI grouped forms. Each maps a word sequence to (op, fixed params).
CLI_ALIASES: dict[tuple[str, ...], tuple[str, dict]] = {
    ("register",): ("mcp_register", {}),
    ("unregister",): ("mcp_unregister", {}),
    ("hooks", "install"): ("hooks_install", {}),
    ("hooks", "uninstall"): ("hooks_uninstall", {}),
    ("hooks", "status"): ("hooks_status", {}),
    ("steam-shortcut", "install"): ("steam_shortcut_install", {}),
    ("steam-shortcut", "uninstall"): ("steam_shortcut_uninstall", {}),
    ("steam-shortcut", "status"): ("steam_shortcut_status", {}),
    ("mangoapp-mask", "install"): ("mangoapp_mask", {"action": "install"}),
    ("mangoapp-mask", "remove"): ("mangoapp_mask", {"action": "remove"}),
    ("mangoapp-mask", "status"): ("mangoapp_mask", {"action": "status"}),
    ("decky-preflight",): ("decky_preflight", {}),
    ("status",): ("get_status", {}),
}

TRANSPORT_COMMANDS = ("daemon", "mcp", "hook")


@dataclass
class LocalContext:
    """Context for ``local`` ops in a CLI / MCP process."""

    paths: object
    runner: object

    def run(self, argv, **kw):
        return self.runner.run(argv, **kw)
