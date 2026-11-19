# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Claude Code and Codex configuration: MCP registration, permissions and lifecycle hooks.

Files (resolved from CLAUDE_CONFIG_DIR / CODEX_HOME / HOME so tests use scratch copies):
  Claude: ~/.claude.json (mcpServers), ~/.claude/settings.json (permissions, hooks)
  Codex:  ~/.codex/config.toml ([mcp_servers.chaotic-pixel]), ~/.codex/hooks.json (hooks)

Design choice (deviation from the plan's `claude mcp add` / `codex mcp add`): both
registrations are written directly with the shared-file contract. That gives a real
``--dry-run`` diff, needs no 300 MB agent binary, and is verified afterwards by the LIVE
step with ``claude mcp get`` / ``codex mcp get``.

Codex hook trust: Chaotic never computes or writes the Codex hook trust hash and never
edits the hooks trust state table; the user reviews the hooks in the Codex TUI. An existing
entry of ours is never rewritten (any change would need a new review).
"""

from __future__ import annotations

import shlex

import hashlib
import json
import tomllib

from ..core.fsutil import read_json, write_json
from ..core.registry import OpError
from ..data.agents import CLAUDE_EVENTS, CODEX_EVENTS
from . import jsondoc, ledger, tomledit
from .sharedfile import edit_shared_file

SERVER = "chaotic-pixel"
ALLOW_RULE = "mcp__chaotic-pixel__*"
MATCHER_EVENTS = {"PreToolUse", "PostToolUse"}
CODEX_TABLE = f"mcp_servers.{SERVER}"


def hook_command(paths, target: str) -> str:
    return f"{shlex.quote(str(paths.launcher))} hook {target}"   # spaces in $HOME


# ---------------------------------------------------------------- reversible edits (see ledger.py)
def _has(doc, keypath) -> bool:
    cur = doc
    for k in keypath:
        if not isinstance(cur, dict) or k not in cur:
            return False
        cur = cur[k]
    return True


def _json_add(paths, path, mutate, verify, dry_run, candidates):
    """Add our entries; remember which of ``candidates`` (JSON key paths) and whether the file
    and its parent directories did not exist before, so removal can take them away again."""
    seen = {"file": False, "created": []}
    inner = jsondoc.json_transform(mutate)

    def transform(raw):
        before = jsondoc.loads(raw)
        new = inner(raw)
        after = jsondoc.loads(new)
        seen["file"] = raw is None
        seen["created"] = [list(c) for c in candidates if not _has(before, c) and _has(after, c)]
        return new

    dirs = ledger.missing_dirs(path)
    res = edit_shared_file(path, transform, verify, dry_run)
    if res.changed and not dry_run:
        ledger.record(paths, path, created_file=seen["file"], dirs=dirs, containers=seen["created"])
    return res


def _json_remove(paths, path, mutate, verify, dry_run, prefix):
    """Remove our entries, then the containers under ``prefix`` we created that are now empty; delete
    the file when we created it and nothing is left in it."""
    e = ledger.entry(paths, path)
    mine = [c for c in e.get("containers", []) if c[:len(prefix)] == list(prefix)]

    def transform(raw):
        doc = jsondoc.loads(raw)
        before = json.dumps(doc, sort_keys=True)
        mutate(doc)
        ledger.drop_empty_containers(doc, mine)
        if e.get("file") and doc == {}:
            return None
        if json.dumps(doc, sort_keys=True) == before:
            return raw
        return jsondoc.dumps(doc, jsondoc.detect_style(raw))

    res = edit_shared_file(path, transform, verify, dry_run, backup_on_delete=False)
    if not dry_run:
        _forget(paths, path, prefix)
    return res


def _forget(paths, path, prefix=None):
    e = ledger.entry(paths, path)
    if prefix is not None:
        e["containers"] = [c for c in e.get("containers", []) if c[:len(prefix)] != list(prefix)]
    if not path.exists():
        ledger.remove_dirs(e.get("dirs", []))
        e = {}
    ledger.update(paths, path, e)


# ---------------------------------------------------------------- hooks (JSON, both clients)
def _hook_present(arr: list, command: str) -> bool:
    return any(isinstance(g, dict) and any(isinstance(h, dict) and h.get("command") == command
                                           for h in g.get("hooks") or []) for g in arr)


def add_hooks(doc: dict, events, command: str) -> None:
    hooks = doc.setdefault("hooks", {})
    for ev in events:
        arr = hooks.setdefault(ev, [])
        if _hook_present(arr, command):
            continue   # leave an existing entry byte-for-byte alone (Codex trust hash)
        entry = {"hooks": [{"type": "command", "command": command, "timeout": 5}]}
        if ev in MATCHER_EVENTS:
            entry = {"matcher": "*", **entry}
        arr.append(entry)


def remove_hooks(doc: dict, command: str) -> None:
    hooks = doc.get("hooks")
    if not isinstance(hooks, dict):
        return
    for ev in list(hooks):
        arr = hooks[ev]
        if not isinstance(arr, list):
            continue
        new_arr = []
        for g in arr:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                kept = [h for h in g["hooks"] if not (isinstance(h, dict) and h.get("command") == command)]
                if len(kept) != len(g["hooks"]):
                    if not kept:
                        continue
                    g = {**g, "hooks": kept}
            new_arr.append(g)
        hooks[ev] = new_arr   # emptied arrays/keys are dropped only if the ledger says we created them


def _foreign_hooks(doc: dict) -> dict:
    """Hook entries with empty event arrays ignored (removal may drop the ones we created)."""
    hooks = doc.get("hooks")
    if not isinstance(hooks, dict):
        return {}
    return {ev: arr for ev, arr in hooks.items() if arr != []}


def hook_events_with(doc: dict, command: str) -> list[str]:
    hooks = doc.get("hooks") if isinstance(doc.get("hooks"), dict) else {}
    return sorted(ev for ev, arr in hooks.items() if isinstance(arr, list) and _hook_present(arr, command))


def _verify_hooks(events, command, removing=False):
    def verify(old, new):
        before, after = jsondoc.loads(old), jsondoc.loads(new)
        if removing:
            ok = not hook_events_with(after, command)
        else:
            ok = set(hook_events_with(after, command)) >= set(events)
        if not ok:
            raise OpError("verify_failed", "hook entries not as expected after the merge")
        # every foreign key except "hooks" must be unchanged
        if jsondoc.without(before, ("hooks",)) != jsondoc.without(after, ("hooks",)):
            raise OpError("verify_failed", "foreign keys changed")
        tmp_b, tmp_a = json.loads(json.dumps(before)), json.loads(json.dumps(after))
        remove_hooks(tmp_b, command)
        remove_hooks(tmp_a, command)
        if _foreign_hooks(tmp_b) != _foreign_hooks(tmp_a):
            raise OpError("verify_failed", "foreign hook entries changed")
    return verify


def _hook_containers(events):
    return [("hooks",)] + [("hooks", ev) for ev in events]


def hooks_install(paths, claude=True, codex=True, dry_run=False) -> dict:
    out = {}
    if claude:
        cmd = hook_command(paths, "claude")
        out["claude"] = _json_add(paths, paths.claude_settings, lambda d: add_hooks(d, CLAUDE_EVENTS, cmd),
                                  _verify_hooks(CLAUDE_EVENTS, cmd), dry_run, _hook_containers(CLAUDE_EVENTS)).as_dict()
    if codex:
        cmd = hook_command(paths, "codex")
        out["codex"] = _json_add(paths, paths.codex_hooks, lambda d: add_hooks(d, CODEX_EVENTS, cmd),
                                 _verify_hooks(CODEX_EVENTS, cmd), dry_run, _hook_containers(CODEX_EVENTS)).as_dict()
        out["codex"]["review_needed"] = (
            "Codex will not run these hooks until you review them: start `codex`, open the hooks review (the TUI "
            f"says 'N hooks need review'; expected command /hooks) and approve the entries whose command is "
            f"`{cmd}`. Approve the chaotic-eink entries in the same pass.")
    return out


def hooks_uninstall(paths, claude=True, codex=True, dry_run=False) -> dict:
    out = {}
    for target, enabled, path in (("claude", claude, paths.claude_settings), ("codex", codex, paths.codex_hooks)):
        if not enabled:
            continue
        cmd = hook_command(paths, target)
        if not path.exists():
            out[target] = {"path": str(path), "changed": False, "notes": ["file does not exist"]}
            continue
        out[target] = _json_remove(paths, path, lambda d, c=cmd: remove_hooks(d, c),
                                   _verify_hooks((), cmd, removing=True), dry_run, ("hooks",)).as_dict()
    return out


def codex_trust(paths) -> dict:
    """Read-only: map our Codex hook entries to trust state (trusted / untrusted / changed / unknown)."""
    cmd = hook_command(paths, "codex")
    hooks_doc = read_json(paths.codex_hooks, {}) or {}
    ours = hook_events_with(hooks_doc, cmd)
    if not ours:
        return {"state": "not_installed"}
    try:
        cfg = tomllib.loads(paths.codex_config.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        cfg = {}
    state = ((cfg.get("hooks") or {}).get("state") or {}) if isinstance(cfg.get("hooks"), dict) else {}
    entry_text = json.dumps({ev: [g for g in hooks_doc["hooks"][ev]] for ev in ours}, sort_keys=True)
    fingerprint = hashlib.sha256(entry_text.encode()).hexdigest()
    matches = {k: v for k, v in state.items() if SERVER in k or cmd in json.dumps(v)}
    if not state:
        verdict = "untrusted"      # no review recorded at all
    elif not matches:
        verdict = "unknown"        # reviews exist but none can be mapped to our entries
    else:
        trusted_values = sorted(str(v.get("trusted_hash")) for v in matches.values() if isinstance(v, dict))
        memo_path = paths.state_dir / "codex-hook-trust.json"
        memo = read_json(memo_path, None)
        if memo is None:
            write_json(memo_path, {"fingerprint": fingerprint, "trusted": trusted_values})
            verdict = "trusted"
        elif memo.get("fingerprint") != fingerprint or memo.get("trusted") != trusted_values:
            verdict = "changed"
        else:
            verdict = "trusted"
    return {"state": verdict, "events": ours,
            "instruction": None if verdict == "trusted" else
            "open `codex`, review the chaotic-pixel hooks (/hooks) and approve them"}


def hooks_status(paths, runner=None) -> dict:
    claude_doc = read_json(paths.claude_settings, {}) or {}
    codex_doc = read_json(paths.codex_hooks, {}) or {}
    cc, cx = hook_command(paths, "claude"), hook_command(paths, "codex")
    status = {
        "claude": {"file": str(paths.claude_settings), "events": hook_events_with(claude_doc, cc),
                   "expected": list(CLAUDE_EVENTS), "wrong_target": hook_events_with(claude_doc, cx)},
        "codex": {"file": str(paths.codex_hooks), "events": hook_events_with(codex_doc, cx),
                  "expected": list(CODEX_EVENTS), "wrong_target": hook_events_with(codex_doc, cc),
                  "trust": codex_trust(paths), "notify_key": None},
    }
    try:
        status["codex"]["notify_key"] = tomllib.loads(paths.codex_config.read_text()).get("notify")
    except (OSError, tomllib.TOMLDecodeError):
        pass
    for v in status.values():
        v["installed"] = set(v["events"]) >= set(v["expected"])
    return status


# ---------------------------------------------------------------- MCP registration
def destructive_tools() -> list[str]:
    from ..ops import load_all
    return sorted(o.name for o in load_all() if o.destructive)


def _claude_server_entry(paths) -> dict:
    return {"type": "stdio", "command": str(paths.launcher), "args": ["mcp"], "env": {}}


def _claude_register(paths, permissions: str, dry_run: bool) -> dict:
    entry = _claude_server_entry(paths)

    def add_server(doc):
        servers = doc.setdefault("mcpServers", {})
        if SERVER not in servers:
            servers[SERVER] = entry

    def verify_server(old, new):
        b, a = jsondoc.loads(old), jsondoc.loads(new)
        if (a.get("mcpServers") or {}).get(SERVER) is None:
            raise OpError("verify_failed", "mcpServers.chaotic-pixel missing after write")
        if jsondoc.without(b, ("mcpServers", SERVER)) != jsondoc.without(a, ("mcpServers", SERVER)) and \
                not (not b.get("mcpServers") and jsondoc.without(a, ("mcpServers",)) == b):
            raise OpError("verify_failed", "foreign keys of ~/.claude.json changed")

    res = {"server": _json_add(paths, paths.claude_json, add_server, verify_server, dry_run,
                               [("mcpServers",)]).as_dict()}
    if permissions != "none":
        ask = [f"mcp__{SERVER}__{t}" for t in destructive_tools()] if permissions == "prompt_destructive" else []

        def add_perms(doc):
            perms = doc.setdefault("permissions", {})
            allow = perms.setdefault("allow", [])
            if ALLOW_RULE not in allow:
                allow.append(ALLOW_RULE)
            if ask:
                lst = perms.setdefault("ask", [])
                for rule in ask:
                    if rule not in lst:
                        lst.append(rule)

        def verify_perms(old, new):
            b, a = jsondoc.loads(old), jsondoc.loads(new)
            if ALLOW_RULE not in ((a.get("permissions") or {}).get("allow") or []):
                raise OpError("verify_failed", "allow rule missing")
            if jsondoc.without(b, ("permissions",)) != jsondoc.without(a, ("permissions",)):
                raise OpError("verify_failed", "foreign keys of settings.json changed")

        res["permissions"] = _json_add(paths, paths.claude_settings, add_perms, verify_perms, dry_run,
                                       [("permissions",), ("permissions", "allow"), ("permissions", "ask")]).as_dict()
    return res


def _codex_register(paths, permissions: str, dry_run: bool) -> dict:
    body = [f"command = {tomledit.toml_str(str(paths.launcher))}", 'args = ["mcp"]',
            "tool_timeout_sec = 120", "startup_timeout_sec = 20",
            'env_vars = ["XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"]']
    if permissions in ("full", "prompt_destructive"):
        body.append('default_tools_approval_mode = "approve"')
    extra = {}
    if permissions == "prompt_destructive":
        extra = {f"tools.{t}": ['approval_mode = "prompt"'] for t in destructive_tools()}

    def transform(raw):
        text = (raw or b"").decode()
        if tomledit.has_table(text, CODEX_TABLE):
            return raw   # already registered: never rewrite
        return tomledit.insert_table(text, CODEX_TABLE, body, extra).encode()

    def verify(old, new):
        a = tomllib.loads(new.decode())
        t = (a.get("mcp_servers") or {}).get(SERVER) or {}
        if t.get("tool_timeout_sec") != 120 or t.get("startup_timeout_sec") != 20 or "env_vars" not in t:
            raise OpError("verify_failed", "codex table incomplete")

    created = {"file": False}

    def tracked(raw):
        created["file"] = raw is None
        return transform(raw)

    dirs = ledger.missing_dirs(paths.codex_config)
    res = edit_shared_file(paths.codex_config, tracked, verify, dry_run).as_dict()
    if res["changed"] and not dry_run:
        ledger.record(paths, paths.codex_config, created_file=created["file"], dirs=dirs)
    try:
        existing = (tomllib.loads(paths.codex_config.read_text()).get("mcp_servers") or {}).get(SERVER)
    except (OSError, tomllib.TOMLDecodeError):
        existing = None
    if not res["changed"] and existing and existing.get("command") != str(paths.launcher):
        res["notes"].append("an existing [mcp_servers.chaotic-pixel] table points elsewhere; left untouched")
    return res


def mcp_register(paths, claude=True, codex=True, permissions="full", dry_run=False) -> dict:
    out = {"permissions": permissions}
    if claude:
        out["claude"] = _claude_register(paths, permissions, dry_run)
    if codex:
        out["codex"] = _codex_register(paths, permissions, dry_run)
    out["verify_live"] = ["claude mcp get chaotic-pixel", "codex mcp get chaotic-pixel   (plain text: expect "
                          "tool_timeout_sec: 120, startup_timeout_sec: 20, default_tools_approval_mode: approve)"]
    return out


def mcp_unregister(paths, claude=True, codex=True, dry_run=False) -> dict:
    out = {}
    if claude:
        def rm_server(doc):
            servers = doc.get("mcpServers")
            if isinstance(servers, dict) and SERVER in servers:
                del servers[SERVER]

        def rm_perms(doc):
            perms = doc.get("permissions")
            if not isinstance(perms, dict):
                return
            ours = {ALLOW_RULE} | {f"mcp__{SERVER}__{t}" for t in destructive_tools()}
            for key in ("allow", "ask"):
                if isinstance(perms.get(key), list):
                    perms[key] = [r for r in perms[key] if r not in ours]
            # emptied lists / permissions{} are dropped only when the ledger says we created them

        out["claude"] = {
            "server": _json_remove(paths, paths.claude_json, rm_server, None, dry_run, ("mcpServers",)).as_dict()
            if paths.claude_json.exists() else {"changed": False},
            "permissions": _json_remove(paths, paths.claude_settings, rm_perms, None, dry_run,
                                        ("permissions",)).as_dict()
            if paths.claude_settings.exists() else {"changed": False}}
    if codex and paths.codex_config.exists():
        created_file = ledger.entry(paths, paths.codex_config).get("file")

        def transform(raw):
            text = raw.decode()
            if tomledit.has_table(text, CODEX_TABLE):
                text = tomledit.remove_table(text, CODEX_TABLE)
            elif not (created_file and not text.strip()):
                return raw
            return None if created_file and not text.strip() else text.encode()
        out["codex"] = edit_shared_file(paths.codex_config, transform, None, dry_run,
                                        backup_on_delete=False).as_dict()
        if not dry_run:
            _forget(paths, paths.codex_config)
    return out


def mcp_register_status(paths) -> dict:
    cj = read_json(paths.claude_json, {}) or {}
    cs = read_json(paths.claude_settings, {}) or {}
    entry = (cj.get("mcpServers") or {}).get(SERVER)
    allow = (cs.get("permissions") or {}).get("allow") or []
    ask = (cs.get("permissions") or {}).get("ask") or []
    if ALLOW_RULE in allow:
        cmode = "prompt_destructive" if any(r.startswith(f"mcp__{SERVER}__") for r in ask) else "full"
    else:
        cmode = "none" if not any(SERVER in r for r in allow + ask) else "custom"
    try:
        ct = (tomllib.loads(paths.codex_config.read_text()).get("mcp_servers") or {}).get(SERVER)
    except (OSError, tomllib.TOMLDecodeError):
        ct = None
    xmode = None
    if ct is not None:
        approve = ct.get("default_tools_approval_mode")
        tools = ct.get("tools") or {}
        xmode = ("prompt_destructive" if tools else "full") if approve == "approve" else \
            ("none" if approve is None and not tools else "custom")
    return {
        "claude": {"registered": entry is not None, "entry": entry,
                   "launcher_ok": bool(entry) and entry.get("command") == str(paths.launcher),
                   "permission_mode": cmode, "file": str(paths.claude_json)},
        "codex": {"registered": ct is not None, "command": (ct or {}).get("command"),
                  "tool_timeout_sec": (ct or {}).get("tool_timeout_sec"),
                  "startup_timeout_sec": (ct or {}).get("startup_timeout_sec"), "env_vars": (ct or {}).get("env_vars"),
                  "permission_mode": xmode, "file": str(paths.codex_config)},
    }

