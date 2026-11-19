# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Agent operations: hook events, agent status, Codex quota and Codex login helpers."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from ..core.fsutil import sha256_file
from ..core.registry import OpError, op
from ..core.schema import CONFIRM, obj, s_enum, s_int, s_str
from ..data.agents import STATES

URL_RE = re.compile(r"https://\S+")


def codex_candidates_list(paths, settings: dict | None = None) -> list[dict]:
    """Every Codex binary we know about, in preference order."""
    home = paths.home
    cands = []
    configured = (settings or {}).get("agent", {}).get("codex_path")
    if configured:
        cands.append(("configured", Path(configured)))
    for d in sorted(paths.vendor_dir.glob("codex-*"), reverse=True):
        cands.append(("vendored", d / "codex"))
    cands.append(("jsaux-bundled", paths.stock_runtime / "ai-agent/codex"))
    cands.append(("path-link", home / ".local/bin/codex"))
    cands.append(("chatgpt-app (alpha, fallback only)", home / ".local/opt/chatgpt/usr/lib/chatgpt/resources/codex"))
    out, seen = [], set()
    for kind, path in cands:
        real = os.path.realpath(path)
        if real in seen or not os.path.isfile(real):
            continue
        seen.add(real)
        out.append({"kind": kind, "path": str(path), "resolves_to": real, "executable": os.access(real, os.X_OK)})
    return out


def resolve_codex(paths, settings: dict | None = None) -> str:
    for c in codex_candidates_list(paths, settings):
        if c["executable"] and "alpha" not in c["kind"]:
            return c["path"]
    raise OpError("codex_missing", "no Codex binary found", hint="see codex_candidates / adopt_codex")


@op("agent_event", "Update the agent state store (normally called by the Claude/Codex hooks). Agent activity "
    "is shown as a small badge on the current screen, never a takeover.",
    obj({"source": s_str(), "event": s_str(), "session_id": s_str(), "state": s_enum(list(STATES) + ["end"]),
         "title": s_str(maxLength=200), "detail": s_str(maxLength=200), "tool": s_str(maxLength=100)},
        ["source", "event"]))
def agent_event(app, p):
    try:
        res = app.agents.event(p["source"], p["event"], p.get("session_id", "default"), p.get("state"),
                               p.get("title", ""), p.get("detail", ""), p.get("tool", ""))
    except ValueError as exc:
        raise OpError("invalid_params", str(exc)) from None
    app.events.publish("agent", res)
    return res


@op("agent_status_get", "Agent sessions per source (claude, codex) with state, title, last tool.", read_only=True)
def agent_status_get(app, p):
    return {"sources": app.agents.by_source(), "badge": app.scheduler.badge()}


@op("agent_clear", "Drop agent sessions (all, one source, or one session).",
    obj({"source": s_str(), "session_id": s_str()}), destructive=True)
def agent_clear(app, p):
    return {"removed": app.agents.clear(p.get("source"), p.get("session_id"))}


@op("agent_quota_get", "Codex usage snapshot: panel payload; the 5 h and 7 d windows and every usage window "
    "(source, length, used percent, reset time); credits; plan; open threads (local + web); tokens per window; status.",
    obj({"refresh": {"type": "boolean", "default": False}}), read_only=True, open_world=True)
def agent_quota_get(app, p):
    prov = app.providers.get("codex_quota")
    app.providers.acquire("op", ("codex_quota",))
    try:
        st = prov.status(force=p["refresh"])
        prov.publish({**st})
    finally:
        app.providers.release("op", ("codex_quota",))
    st = dict(st)
    st["sessions"] = [{k: v for k, v in s.items()} for s in st["sessions"]]
    return st


@op("agent_quota_push", "Push the AI Agent screen payload manually (stock /v1/aiagent shape).",
    obj({"conversations": s_int(minimum=0, maximum=999), "primary_percent": s_int(minimum=-1, maximum=100),
         "secondary_percent": s_int(minimum=-1, maximum=100), "tokens_primary": s_str(maxLength=8),
         "tokens_secondary": s_str(maxLength=8)},
        ["conversations", "primary_percent", "secondary_percent", "tokens_primary", "tokens_secondary"]))
def agent_quota_push(app, p):
    payload = {"conversations": p["conversations"], "primaryPercent": p["primary_percent"],
               "secondaryPercent": p["secondary_percent"], "tokensPrimary": p["tokens_primary"],
               "tokensSecondary": p["tokens_secondary"]}
    app.providers.get("codex_quota").push(payload)
    app.scheduler.force()
    return {"payload": payload}


@op("codex_candidates", "Every Codex binary found, with version source and SHA-256.", read_only=True, local=True)
def codex_candidates(ctx, p):
    out = []
    for c in codex_candidates_list(ctx.paths):
        try:
            c["sha256"] = sha256_file(Path(c["resolves_to"]))
        except OSError:
            c["sha256"] = None
        out.append(c)
    return {"candidates": out}


@op("codex_login_start", "Start `codex login` in its own transient unit and return the login URL it prints.",
    obj({"confirm": CONFIRM}), guarded=True, open_world=True)
def codex_login_start(app, p):
    codex = resolve_codex(app.paths, app.config.settings)
    logf = app.paths.state_dir / "codex-login.log"
    logf.write_text("")
    r = app.runner.run(["systemd-run", "--user", "--collect", "--quiet", "--unit=chaotic-pixel-codex-login",
                        "-p", f"StandardOutput=file:{logf}", "-p", f"StandardError=file:{logf}",
                        "-p", "MemoryMax=1G", "-p", "RuntimeMaxSec=900", "--", codex, "login"], timeout=10)
    if not r.ok:
        raise OpError("login_start_failed", r.err.strip() or "systemd-run failed")
    url = None
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and url is None:
        m = URL_RE.search(logf.read_text(errors="replace"))
        url = m.group(0) if m else None
        time.sleep(0.25)
    return {"url": url, "log": str(logf), "note": "finish the login in the browser; codex_login_status checks it"}


def checked_codex_path(path: str) -> str:
    """'' (auto) or the real path of an executable file named 'codex'; else OpError."""
    path = (path or "").strip()
    if not path:
        return ""
    real = os.path.realpath(os.path.expanduser(path))
    if os.path.basename(real) != "codex" or not os.path.isfile(real) or not os.access(real, os.X_OK):
        raise OpError("invalid_params", f"{path} is not an executable file named 'codex'")
    return real


@op("codex_set_path", "Set (or clear with an empty path) the Codex binary Chaotic runs. The file must be an "
    "executable named 'codex'. Asks for confirmation: it chooses a program that will be executed. Over HTTP it "
    "also needs the per-boot admin token (the CLI and MCP server send it).",
    obj({"path": s_str(), "confirm": CONFIRM}, ["path"]), guarded=True, destructive=True, admin=True)
def codex_set_path(app, p):
    # a daemon op (not ``local``): the running daemon holds the config in memory, so a CLI/MCP
    # process writing config.json itself would be overwritten (and LocalContext has no .config)
    path = checked_codex_path(p.get("path") or "")
    app.config.update_settings({"agent": {"codex_path": path}})
    return {"codex_path": path or "(auto)"}


@op("codex_login_status", "Whether Codex is logged in (runs `codex login status` isolated).")
def codex_login_status(app, p):
    codex = resolve_codex(app.paths, app.config.settings)
    r = app.runner.run_isolated([codex, "login", "status"], mem_max="1G", timeout=30)
    return {"logged_in": r.ok, "output": (r.text + r.err).strip()[-500:], "binary": codex}


@op("codex_logout", "Log Codex out (`codex logout`).", obj({"confirm": CONFIRM}), guarded=True, destructive=True)
def codex_logout(app, p):
    codex = resolve_codex(app.paths, app.config.settings)
    r = app.runner.run_isolated([codex, "logout"], mem_max="1G", timeout=30)
    return {"ok": r.ok, "output": (r.text + r.err).strip()[-500:]}
