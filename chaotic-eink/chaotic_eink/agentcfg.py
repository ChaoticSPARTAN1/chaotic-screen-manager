# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Merge-safe edits of the shared agent configuration files.

Files: Claude ``.claude.json`` (written by ``claude mcp add`` itself) and
``settings.json``; Codex ``config.toml`` and ``hooks.json``.  ``CLAUDE_CONFIG_DIR`` and
``CODEX_HOME`` relocate them, which is how every test runs on scratch copies.

Rules for every write (shared with the Pixel side's contract):
1. re-check mtime/size/sha256 right before the atomic rename; if the file changed
   since it was read, redo the merge on the new content (at most 3 times);
2. snapshot ``<file>.chaotic-eink-bak-<UTC>`` immediately before each write;
3. verify by dict equality of everything that is not ours (parse both, strip ours);
4. on a mismatch remove only our entries from the current file -- never restore a
   whole backup over a file other programs write;
5. ``dry_run`` computes the result in memory and returns a unified diff, writing nothing;
6. idempotent: a second run is an empty diff.
"""
from __future__ import annotations

import shlex

import copy
import datetime as _dt
import difflib
import hashlib
import json
import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from . import paths, tomledit

SERVER = paths.MCP_SERVER_NAME
ALLOW_RULE = f"mcp__{SERVER}__*"
SERVER_RULE = f"mcp__{SERVER}"
PERMISSION_LEVELS = ("full", "prompt_destructive", "none")
CODEX_APPROVAL_KEY = "default_tools_approval_mode"
CLAUDE_TOOL_EVENTS = ("PreToolUse", "PostToolUse")
CLAUDE_OTHER_EVENTS = ("UserPromptSubmit", "Stop", "StopFailure", "SessionStart", "SessionEnd",
                       "Notification", "PermissionRequest")
CODEX_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest",
                "Stop", "Interrupt", "SessionEnd")
CODEX_SCHEMA_EVIDENCE = ("Codex 0.162.1 binary carries serde struct 'ConfiguredHookMatcherGroup' with 2 "
                         "fields (matcher, hooks) and the Claude-style hook event names; firing is "
                         "confirmed on a real install")


class ConfigEditError(RuntimeError):
    pass


# -- locations -----------------------------------------------------------------------

def claude_config_dir() -> Optional[Path]:
    value = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(value) if value else None


def claude_json() -> Path:
    base = claude_config_dir()
    return base / ".claude.json" if base else Path.home() / ".claude.json"


def claude_settings() -> Path:
    base = claude_config_dir()
    return (base or Path.home() / ".claude") / "settings.json"


def codex_home() -> Path:
    value = os.environ.get("CODEX_HOME", "").strip()
    return Path(value) if value else Path.home() / ".codex"


def codex_config() -> Path:
    return codex_home() / "config.toml"


def codex_hooks() -> Path:
    return codex_home() / "hooks.json"


def mcp_command() -> str:
    return str(paths.wrapper_path("chaotic-eink-mcp"))


def hook_command(provider: str) -> str:
    return f"{shlex.quote(str(paths.wrapper_path('chaotic-eink')))} hook {provider}"   # spaces in $HOME


def destructive_tools() -> list[str]:
    from .mcp_tools import TOOLS
    return sorted(name for name, tool in TOOLS.items() if tool.annotations.get("destructiveHint"))


# -- the safe-write engine -------------------------------------------------------------

@dataclass
class Change:
    path: Path
    diff: str = ""
    written: bool = False
    backup: Optional[str] = None
    notes: list = field(default_factory=list)
    commands: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"path": str(self.path), "changed": bool(self.diff), "written": self.written,
                "backup": self.backup, "notes": self.notes, "commands": self.commands, "diff": self.diff}


def _fingerprint(path: Path) -> tuple:
    try:
        data = path.read_bytes()
        st = path.stat()
        return (st.st_mtime_ns, st.st_size, hashlib.sha256(data).hexdigest())
    except FileNotFoundError:
        return (None, None, None)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _parse(kind: str, text: str) -> Any:
    if not text.strip():
        return {}
    return json.loads(text) if kind == "json" else tomllib.loads(text)


def _diff(path: Path, before: str, after: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        f"a/{path}", f"b/{path}"))


def backup(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = path.with_name(f"{path.name}.chaotic-eink-bak-{stamp}")
    shutil.copy2(path, target)
    return str(target)


def safe_update(path: Path, kind: str, transform: Callable[[str], str], strip_ours: Callable[[Any], Any],
                *, dry_run: bool, attempts: int = 3, hook_before_rename: Callable[[], None] | None = None) -> Change:
    change = Change(path)
    for _attempt in range(attempts):
        before_fp = _fingerprint(path)
        before = _read(path)
        after = transform(before)
        try:
            parsed_after = _parse(kind, after)
            parsed_before = _parse(kind, before)
        except (ValueError, tomllib.TOMLDecodeError) as error:
            raise ConfigEditError(f"{path}: result does not parse: {error}") from error
        change.diff = _diff(path, before, after)
        if before == after or dry_run:
            return change
        change.backup = backup(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.chaotic-eink-tmp")
        tmp.write_text(after, encoding="utf-8")
        if path.exists():
            shutil.copymode(path, tmp)
        _parse(kind, tmp.read_text(encoding="utf-8"))
        if hook_before_rename:
            hook_before_rename()
        if _fingerprint(path) != before_fp:
            tmp.unlink(missing_ok=True)
            change.notes.append("file changed during the merge; redone on the new content")
            continue
        os.replace(tmp, path)
        change.written = True
        if strip_ours(copy.deepcopy(parsed_before)) != strip_ours(copy.deepcopy(parsed_after)):
            change.notes.append("foreign content differed after the write; removed only our entries")
            current = _read(path)
            cleaned = _remove_ours_text(kind, current, strip_ours)
            path.write_text(cleaned, encoding="utf-8")
            raise ConfigEditError(f"{path}: verification failed; our entries were removed, nothing else touched")
        return change
    raise ConfigEditError(f"{path}: kept changing during {attempts} merge attempts; nothing written")


def _remove_ours_text(kind: str, text: str, strip_ours) -> str:
    if kind == "json":
        return json.dumps(strip_ours(_parse(kind, text)), indent=2, ensure_ascii=False) + "\n"
    return tomledit.remove_table(text, f"mcp_servers.{SERVER}")


def _prune_empty(node: dict, *keys: str) -> None:
    """Remove now-empty containers along ``keys`` (deepest first)."""
    chain = [node]
    for key in keys[:-1]:
        nxt = chain[-1].get(key)
        if not isinstance(nxt, dict):
            break
        chain.append(nxt)
    for depth in range(len(chain) - 1, -1, -1):
        container, key = chain[depth], keys[depth]
        if key in container and container[key] in ({}, []):
            del container[key]


def _dump_json(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


# -- "Chaotic created this" markers (byte-reversible uninstall) ------------------------
# Only containers Chaotic itself created are removed again when they end up empty: a
# hooks.json that did not exist before ``hooks install --codex``, and a top-level
# ``mcpServers`` that ``.claude.json`` did not have before ``register``.

def _created_markers_path() -> Path:
    return paths.config_dir() / "agentcfg-created.json"


def _created_markers() -> dict:
    try:
        data = json.loads(_created_markers_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _set_created_marker(key: str, path: Optional[Path]) -> None:
    data = _created_markers()
    if path is None:
        if key not in data:
            return
        data.pop(key)
    else:
        data[key] = str(path)
    target = _created_markers_path()
    if not data:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def _marked(key: str, path: Path) -> bool:
    return _created_markers().get(key) == str(path)


def _drop_empty_mcp_servers_text(text: str) -> str:
    """Remove a top-level ``"mcpServers": {}`` from JSON text without re-serializing the
    rest (``.claude.json`` is Claude's file).  Returns ``text`` unchanged when unsure."""
    import re
    data = _parse("json", text)
    if not isinstance(data, dict) or data.get("mcpServers") != {}:
        return text
    for pattern in (r',\s*"mcpServers"\s*:\s*\{\s*\}(?=\s*[,}])', r'"mcpServers"\s*:\s*\{\s*\}\s*,\s*',
                    r'"mcpServers"\s*:\s*\{\s*\}'):
        for match in re.finditer(pattern, text):
            candidate = text[:match.start()] + text[match.end():]
            try:
                parsed = json.loads(candidate)
            except ValueError:
                continue
            expected = dict(data)
            expected.pop("mcpServers")
            if parsed == expected:
                return candidate
    return text


def _strip_empty_mcp_servers(data: Any) -> Any:
    if isinstance(data, dict) and data.get("mcpServers") == {}:
        data.pop("mcpServers")
    return data


# -- Claude: permissions --------------------------------------------------------------

def strip_claude_settings(data: dict) -> dict:
    perms = data.get("permissions")
    if isinstance(perms, dict):
        for key in ("allow", "ask"):
            if isinstance(perms.get(key), list):
                perms[key] = [r for r in perms[key] if not (isinstance(r, str) and (r == ALLOW_RULE or r.startswith(f"mcp__{SERVER}__")))]
                _prune_empty(data, "permissions", key)
        _prune_empty(data, "permissions")
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks):
            hooks[event] = [g for g in hooks[event] if not _is_our_group(g, "claude")] if isinstance(hooks[event], list) else hooks[event]
            _prune_empty(data, "hooks", event)
        _prune_empty(data, "hooks")
    return data


def _permission_transform(level: str) -> Callable[[str], str]:
    def transform(text: str) -> str:
        data = _parse("json", text) or {}
        perms = data.setdefault("permissions", {}) if level != "none" else data.get("permissions", {})
        if level == "none":
            if isinstance(perms, dict):
                for key in ("allow", "ask"):
                    if isinstance(perms.get(key), list):
                        perms[key] = [r for r in perms[key] if not (r == ALLOW_RULE or str(r).startswith(f"mcp__{SERVER}__"))]
                        _prune_empty(data, "permissions", key)
                _prune_empty(data, "permissions")
            return _dump_json(data) if text.strip() or data else text
        allow = perms.setdefault("allow", [])
        if ALLOW_RULE not in allow and SERVER_RULE not in allow:
            allow.append(ALLOW_RULE)
        ask = perms.get("ask", [])
        wanted_ask = [f"mcp__{SERVER}__{t}" for t in destructive_tools()] if level == "prompt_destructive" else []
        ask = [r for r in ask if not (str(r).startswith(f"mcp__{SERVER}__") and r not in wanted_ask)]
        ask += [r for r in wanted_ask if r not in ask]
        if ask:
            perms["ask"] = ask
        else:
            perms.pop("ask", None)
        new = _dump_json(data)
        return text if text.strip() and _parse("json", text) == data else new
    return transform


# -- Claude: MCP server entry (via `claude mcp add`) --------------------------------

def claude_server_entry() -> Optional[dict]:
    try:
        data = _parse("json", _read(claude_json()))
    except ValueError:
        return None
    return (data.get("mcpServers") or {}).get(SERVER)


def _claude_bin(explicit: str | None) -> Optional[str]:
    return explicit or os.environ.get("CHAOTIC_EINK_CLAUDE_BIN") or shutil.which("claude")


def register_claude(*, level: str, dry_run: bool, claude_bin: str | None = None) -> list[Change]:
    changes = []
    entry = claude_server_entry()
    command = [_claude_bin(claude_bin) or "claude", "mcp", "add", "--scope", "user", SERVER, "--", mcp_command()]
    server_change = Change(claude_json(), commands=[" ".join(command)])
    if entry and entry.get("command") == mcp_command():
        server_change.notes.append("server entry already present; `claude mcp add` skipped")
        server_change.commands = []
    elif dry_run:
        before = _read(claude_json())
        data = _parse("json", before) or {}
        data.setdefault("mcpServers", {})[SERVER] = {"type": "stdio", "command": mcp_command(), "args": [], "env": {}}
        server_change.diff = _diff(claude_json(), before, _dump_json(data))
        server_change.notes.append("diff is the expected effect of the command; Claude writes the file itself")
    else:
        binary = _claude_bin(claude_bin)
        if not binary:
            raise ConfigEditError("claude CLI not found on PATH")
        before = _parse("json", _read(claude_json())) or {}
        created_container = "mcpServers" not in before
        server_change.backup = backup(claude_json())
        env = dict(os.environ)
        proc = subprocess.run(command, capture_output=True, text=True, timeout=60, env=env)
        if proc.returncode != 0:
            raise ConfigEditError(f"claude mcp add failed: {proc.stderr.strip() or proc.stdout.strip()}")
        after = _parse("json", _read(claude_json())) or {}
        others_before = {k: v for k, v in (before.get("mcpServers") or {}).items() if k != SERVER}
        others_after = {k: v for k, v in (after.get("mcpServers") or {}).items() if k != SERVER}
        if others_before != others_after:
            server_change.notes.append("WARNING: other MCP servers changed during `claude mcp add` (Claude's writer)")
        server_change.written = True
        server_change.diff = "(written by claude mcp add)"
        if created_container:
            _set_created_marker("claude_mcpServers", claude_json())
    changes.append(server_change)
    changes.append(safe_update(claude_settings(), "json", _permission_transform(level), strip_claude_settings,
                               dry_run=dry_run))
    return changes


def unregister_claude(*, dry_run: bool, claude_bin: str | None = None) -> list[Change]:
    changes = []
    if claude_server_entry() is not None:
        command = [_claude_bin(claude_bin) or "claude", "mcp", "remove", "--scope", "user", SERVER]
        change = Change(claude_json(), commands=[" ".join(command)])
        if not dry_run:
            binary = _claude_bin(claude_bin)
            if not binary:
                raise ConfigEditError("claude CLI not found on PATH")
            change.backup = backup(claude_json())
            proc = subprocess.run(command, capture_output=True, text=True, timeout=60)
            if proc.returncode != 0:
                raise ConfigEditError(f"claude mcp remove failed: {proc.stderr.strip()}")
            change.written = True
        changes.append(change)
    if _marked("claude_mcpServers", claude_json()):
        # Claude's own remover leaves `"mcpServers": {}`; it was not there before register.
        tidy = safe_update(claude_json(), "json", _drop_empty_mcp_servers_text, _strip_empty_mcp_servers,
                           dry_run=dry_run)
        if tidy.diff or not dry_run:
            if tidy.diff:
                tidy.notes.append("removed the empty mcpServers object Chaotic's register created")
            changes.append(tidy)
        if not dry_run:
            _set_created_marker("claude_mcpServers", None)
    changes.append(safe_update(claude_settings(), "json", _permission_transform("none"), strip_claude_settings,
                               dry_run=dry_run))
    return changes


# -- Codex: MCP table ---------------------------------------------------------------

def strip_codex_config(data: dict) -> dict:
    servers = data.get("mcp_servers")
    if isinstance(servers, dict):
        servers.pop(SERVER, None)
        _prune_empty(data, "mcp_servers")
    return data


def codex_table_values(level: str) -> dict:
    values: dict[str, Any] = {"startup_timeout_sec": 20, "tool_timeout_sec": 300}
    if level in ("full", "prompt_destructive"):
        values[CODEX_APPROVAL_KEY] = "approve"
    return values


def _codex_direct_table(text: str) -> str:
    """What ``codex mcp add`` writes, done with tomledit (dry-run / no-CLI path)."""
    uid = os.getuid()
    table = f"mcp_servers.{SERVER}"
    text = tomledit.set_keys(text, table, {"command": mcp_command(), "args": []})
    return tomledit.set_keys(text, f"{table}.env", {
        "XDG_RUNTIME_DIR": f"/run/user/{uid}", "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus"})


def _codex_level_transform(level: str) -> Callable[[str], str]:
    def transform(text: str) -> str:
        table = f"mcp_servers.{SERVER}"
        if tomledit.table_span(text, table) is None:
            text = _codex_direct_table(text)
        if level == "none":
            text = tomledit.remove_keys(text, table, [CODEX_APPROVAL_KEY])
        text = tomledit.set_keys(text, table, codex_table_values(level))
        for tool in destructive_tools():
            text = tomledit.remove_table(text, f"{table}.tools.{tool}")
        if level == "prompt_destructive":
            for tool in destructive_tools():
                text = tomledit.set_keys(text, f"{table}.tools.{tool}", {"approval_mode": "prompt"})
        return text
    return transform


def _codex_bin(explicit: str | None) -> Optional[str]:
    return explicit or os.environ.get("CHAOTIC_EINK_CODEX_BIN") or shutil.which("codex")


def register_codex(*, level: str, dry_run: bool, codex_bin: str | None = None, use_cli: bool = False) -> list[Change]:
    """Write our ``[mcp_servers.chaotic-eink]`` table.  Default: direct, text-preserving
    tomledit (verified dict-equal for every foreign table).  ``use_cli`` runs
    ``codex mcp add`` instead -- measured on 0.162.1 with a scratch copy of the real
    config: it re-serializes the whole file (drops ``args = []`` of other servers,
    turns ``120`` into ``120.0``, reorders env tables), so it is opt-in only."""
    path = codex_config()
    uid = os.getuid()
    command = [_codex_bin(codex_bin) or "codex", "mcp", "add", SERVER,
               "--env", f"XDG_RUNTIME_DIR=/run/user/{uid}",
               "--env", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus", "--", mcp_command()]
    exists = tomledit.table_span(_read(path), f"mcp_servers.{SERVER}") is not None
    changes = []
    if not exists and use_cli and not dry_run:
        binary = _codex_bin(codex_bin)
        if binary:
            before_text = _read(path)
            change = Change(path, commands=[" ".join(command)])
            change.backup = backup(path)
            env = dict(os.environ)
            proc = subprocess.run(command, capture_output=True, text=True, timeout=60, env=env)
            if proc.returncode != 0:
                raise ConfigEditError(f"codex mcp add failed: {proc.stderr.strip() or proc.stdout.strip()}")
            after_text = _read(path)
            if strip_codex_config(_parse("toml", before_text)) != strip_codex_config(_parse("toml", after_text)):
                change.notes.append("WARNING: codex mcp add changed foreign tables (not dict-equal); see backup")
            else:
                change.notes.append("codex mcp add left every foreign table dict-equal")
            change.diff = _diff(path, before_text, after_text)
            change.written = True
            changes.append(change)
    level_change = safe_update(path, "toml", _codex_level_transform(level), strip_codex_config, dry_run=dry_run)
    if not exists and (dry_run or not use_cli or not _codex_bin(codex_bin)):
        level_change.commands.append(" ".join(command) + "   (equivalent table written directly)")
    changes.append(level_change)
    return changes


def unregister_codex(*, dry_run: bool) -> list[Change]:
    return [safe_update(codex_config(), "toml", lambda t: tomledit.remove_table(t, f"mcp_servers.{SERVER}"),
                        strip_codex_config, dry_run=dry_run)]


# -- hooks ---------------------------------------------------------------------------

def _is_our_group(group: Any, provider: str) -> bool:
    if not isinstance(group, dict):
        return False
    return any(isinstance(h, dict) and h.get("command") == hook_command(provider) for h in group.get("hooks") or [])


def _hook_object(provider: str, *, use_async: bool, tool_event: bool) -> dict:
    hook = {"type": "command", "command": hook_command(provider), "timeout": 2}
    if use_async and tool_event and provider == "claude":
        hook["async"] = True
    return hook


def hook_groups(provider: str, *, use_async: bool = True) -> dict[str, dict]:
    events = CLAUDE_TOOL_EVENTS + CLAUDE_OTHER_EVENTS if provider == "claude" else CODEX_EVENTS
    out = {}
    for event in events:
        tool_event = event in CLAUDE_TOOL_EVENTS
        group: dict[str, Any] = {"hooks": [_hook_object(provider, use_async=use_async, tool_event=tool_event)]}
        if tool_event:
            group = {"matcher": "*", **group}
        out[event] = group
    return out


def strip_hooks_file(provider: str):
    def strip(data: dict) -> dict:
        hooks = data.get("hooks")
        if isinstance(hooks, dict):
            for event in list(hooks):
                if isinstance(hooks[event], list):
                    hooks[event] = [g for g in hooks[event] if not _is_our_group(g, provider)]
                    _prune_empty(data, "hooks", event)
            _prune_empty(data, "hooks")
        return data
    return strip


def _hooks_transform(provider: str, *, install: bool, use_async: bool) -> Callable[[str], str]:
    def transform(text: str) -> str:
        data = _parse("json", text) or {}
        original = copy.deepcopy(data)
        data = strip_hooks_file(provider)(data)
        if install:
            hooks = data.setdefault("hooks", {})
            for event, group in hook_groups(provider, use_async=use_async).items():
                hooks.setdefault(event, []).append(group)
        if data == original:
            return text
        return _dump_json(data) if data or text.strip() else text
    return transform


def hooks_install(*, claude: bool, codex: bool, use_async: bool, dry_run: bool,
                  confirm_codex_schema: bool = False) -> list[Change]:
    changes = []
    if claude:
        changes.append(safe_update(claude_settings(), "json", _hooks_transform("claude", install=True, use_async=use_async),
                                   strip_claude_settings, dry_run=dry_run))
    if codex:
        if not dry_run and not confirm_codex_schema:
            raise ConfigEditError("Codex hooks schema not confirmed end-to-end on this machine. Evidence: "
                                  + CODEX_SCHEMA_EVIDENCE + ". Re-run with --confirm-codex-schema to write.")
        created = not codex_hooks().exists()
        change = safe_update(codex_hooks(), "json", _hooks_transform("codex", install=True, use_async=False),
                             strip_hooks_file("codex"), dry_run=dry_run)
        if created and change.written:
            _set_created_marker("codex_hooks", codex_hooks())
        change.notes.append("Codex runs new hooks only after review: start Codex once, open /hooks, review the "
                            "Chaotic E-Ink entries and choose Trust (the user's one-time action).")
        changes.append(change)
    return changes


def hooks_uninstall(*, claude: bool, codex: bool, dry_run: bool) -> list[Change]:
    changes = []
    if claude:
        changes.append(safe_update(claude_settings(), "json", _hooks_transform("claude", install=False, use_async=True),
                                   strip_claude_settings, dry_run=dry_run))
    if codex and codex_hooks().exists():
        path = codex_hooks()
        change = safe_update(path, "json", _hooks_transform("codex", install=False, use_async=False),
                             strip_hooks_file("codex"), dry_run=dry_run)
        if _marked("codex_hooks", path):
            after = _hooks_transform("codex", install=False, use_async=False)(_read(path)) if dry_run else _read(path)
            if _parse("json", after) == {}:
                # Chaotic created this file and only our groups were in it: remove it again.
                if dry_run:
                    change.notes.append(f"would delete {path} (created by Chaotic, now empty)")
                else:
                    path.unlink(missing_ok=True)
                    change.notes.append(f"deleted {path} (created by Chaotic, now empty)")
                    _set_created_marker("codex_hooks", None)
                    change.written = True
        changes.append(change)
    return changes


def _installed_events(path: Path, provider: str) -> list[str]:
    try:
        data = _parse("json", _read(path)) or {}
    except ValueError:
        return []
    hooks = data.get("hooks") or {}
    return sorted(e for e, groups in hooks.items() if isinstance(groups, list) and any(_is_our_group(g, provider) for g in groups))


def hooks_status(codex_events_seen: Optional[int] = None) -> dict:
    claude_events = _installed_events(claude_settings(), "claude")
    codex_events = _installed_events(codex_hooks(), "codex")
    trusted_hint = False
    try:
        state = (_parse("toml", _read(codex_config())) or {}).get("hooks", {}).get("state", {})
        trusted_hint = bool(state)
    except (ValueError, tomllib.TOMLDecodeError):
        state = {}
    if not codex_events:
        codex_state = "not installed"
    elif codex_events_seen:
        codex_state = "installed and trusted (events received)"
    elif trusted_hint:
        codex_state = "installed; a hooks.state entry exists but no Codex event reached the daemon yet (not confirmed)"
    else:
        codex_state = "installed but untrusted (not confirmed): open Codex, /hooks, Trust"
    wrapper_ok = paths.wrapper_path("chaotic-eink").exists()
    return {"claude": {"installed": bool(claude_events), "events": claude_events, "file": str(claude_settings())},
            "codex": {"state": codex_state, "events": codex_events, "file": str(codex_hooks())},
            "wrapper_present": wrapper_ok}


def mcp_status() -> dict:
    claude_entry = claude_server_entry()
    try:
        settings = _parse("json", _read(claude_settings())) or {}
    except ValueError:
        settings = {}
    perms = settings.get("permissions") or {}
    allow = perms.get("allow") or []
    ask = [r for r in perms.get("ask") or [] if str(r).startswith(f"mcp__{SERVER}__")]
    claude_level = "none"
    if ALLOW_RULE in allow or SERVER_RULE in allow:
        claude_level = "prompt_destructive" if ask else "full"
    try:
        codex = (_parse("toml", _read(codex_config())) or {}).get("mcp_servers", {}).get(SERVER)
    except (ValueError, tomllib.TOMLDecodeError):
        codex = None
    codex_level = "none"
    if codex:
        if codex.get(CODEX_APPROVAL_KEY) == "approve":
            tools = codex.get("tools") or {}
            codex_level = "prompt_destructive" if any((t or {}).get("approval_mode") == "prompt" for t in tools.values()) else "full"
    chatgpt_codex = Path.home() / ".local/opt/chatgpt/usr/lib/chatgpt/resources/codex"
    return {
        "claude": {"registered": bool(claude_entry), "command": (claude_entry or {}).get("command"),
                   "expected_command": mcp_command(), "permission_level": claude_level, "file": str(claude_json())},
        "codex": {"registered": bool(codex), "command": (codex or {}).get("command"),
                  "tool_timeout_sec": (codex or {}).get("tool_timeout_sec"),
                  "env": sorted(((codex or {}).get("env") or {}).keys()),
                  "permission_level": codex_level, "file": str(codex_config()),
                  "chatgpt_bundled_codex_shares_config": chatgpt_codex.exists()},
        "register_command": f"chaotic-eink register --claude --codex --permissions full",
    }
