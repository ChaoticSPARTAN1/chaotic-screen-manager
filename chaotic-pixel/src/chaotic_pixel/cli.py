# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Command line, generated from the op registry.

    chaotic-pixel <op> [--param value ...] [--json '{...}']
    chaotic-pixel daemon [--port-device PTY]      (transport, not an op)
    chaotic-pixel mcp                              (transport)
    chaotic-pixel hook claude|codex                (transport)

``-`` and ``_`` are interchangeable in op names; grouped forms such as
``hooks install --claude`` come from ``CLI_ALIASES``. Local ops run in this process;
everything else is a POST to the daemon (``admin`` ops carry the per-boot admin token read from
the user's runtime dir, see core/admin_token.py).
"""

from __future__ import annotations

import argparse
import json
import sys

from .api.client import DaemonUnreachable, call
from .core import admin_token
from .core.registry import CLI_ALIASES, TRANSPORT_COMMANDS, LocalContext, OpError
from .core.spawn import Runner
from .ops import load_all
from .paths import Paths

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_DAEMON_DOWN = 0, 1, 2, 3


def _add_param(sp: argparse.ArgumentParser, name: str, schema: dict) -> None:
    flag = "--" + name.replace("_", "-")
    t = schema.get("type")
    help_ = schema.get("description", "")
    if t == "boolean":
        sp.add_argument(flag, dest=name, action=argparse.BooleanOptionalAction, default=None, help=help_)
    elif t == "integer":
        sp.add_argument(flag, dest=name, type=int, help=help_)
    elif t == "number":
        sp.add_argument(flag, dest=name, type=float, help=help_)
    elif t in ("object", "array") or isinstance(t, list):
        sp.add_argument(flag, dest=name, type=json.loads, help=(help_ + " (JSON)").strip())
    else:
        sp.add_argument(flag, dest=name, choices=schema.get("enum"), help=help_)


def build_parser(registry) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="chaotic-pixel", description="Chaotic Pixel: JSAUX PIXEL LED panel control")
    sub = ap.add_subparsers(dest="command", metavar="<op>")
    d = sub.add_parser("daemon", help="run the daemon (systemd runs this)")
    d.add_argument("--port-device", help="dev instance only: a pty from tools/virtual_panel.py")
    sub.add_parser("mcp", help="MCP server on stdio (Claude Code / Codex start this)")
    h = sub.add_parser("hook", help="agent hook entry point (reads the hook JSON on stdin)")
    h.add_argument("target", choices=["claude", "codex"])
    for op in registry:
        sp = sub.add_parser(op.name, help=op.description.split(". ")[0][:120], description=op.description)
        for name, schema in op.params.get("properties", {}).items():
            _add_param(sp, name, schema)
        sp.add_argument("--json", dest="_json", type=json.loads, help="all params as one JSON object")
    return ap


def normalize_argv(argv: list[str]) -> tuple[list[str], dict]:
    """Resolve grouped aliases and '-' vs '_' in the op name; returns (argv, fixed params)."""
    for words, (opname, fixed) in sorted(CLI_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if [w.replace("_", "-") for w in argv[: len(words)]] == list(words):
            return [opname] + argv[len(words):], dict(fixed)
    if argv and not argv[0].startswith("-") and argv[0] not in TRANSPORT_COMMANDS:
        argv = [argv[0].replace("-", "_")] + argv[1:]
    return argv, {}


def collect_params(op, ns: argparse.Namespace, fixed: dict, raw_argv: list[str]) -> dict:
    params = dict(fixed)
    if getattr(ns, "_json", None):
        params.update(ns._json)
    for name in op.params.get("properties", {}):
        v = getattr(ns, name, None)
        if v is not None:
            params[name] = v
    # "--claude" alone means "only Claude"
    props = op.params.get("properties", {})
    if "claude" in props and "codex" in props:
        given = {c for c in ("claude", "codex") if f"--{c}" in raw_argv}
        if len(given) == 1:
            other = ({"claude", "codex"} - given).pop()
            params.setdefault(other, False)
    return params


def print_result(res: dict) -> None:
    out = dict(res)
    if "png_base64" in out:
        out["png_base64"] = f"<{len(out['png_base64'])} base64 chars; use --json or the HTTP API to get the image>"
    print(json.dumps(out, indent=2, default=str, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    registry = load_all()
    argv, fixed = normalize_argv(argv)
    ap = build_parser(registry)
    if not argv:
        ap.print_help()
        return EXIT_USAGE
    ns = ap.parse_args(argv)
    if ns.command == "daemon":
        from .core.daemon import main_daemon
        return main_daemon(ns.port_device)
    if ns.command == "mcp":
        from .mcp.server import main as mcp_main
        return mcp_main()
    if ns.command == "hook":
        from .hooks.hook import main as hook_main
        return hook_main(ns.target)
    op = registry.get(ns.command)
    params = collect_params(op, ns, fixed, argv)
    paths = Paths.from_env()
    if op.local:
        try:
            res = registry.call(LocalContext(paths, Runner()), op.name, params)
        except OpError as exc:
            res = exc.as_dict()
    else:
        try:
            res = call(paths.base_url, op.name, params, token=admin_token.read(paths) if op.admin else None)
        except DaemonUnreachable as exc:
            print(json.dumps({"ok": False, "error": "daemon_unreachable", "message": str(exc),
                              "hint": "systemctl --user start chaotic-pixel   (or: chaotic-pixel service --action "
                                      "start); `chaotic-pixel doctor` explains what is wrong"}, indent=2))
            return EXIT_DAEMON_DOWN
    print_result(res)
    return EXIT_OK if res.get("ok", True) else EXIT_FAIL
