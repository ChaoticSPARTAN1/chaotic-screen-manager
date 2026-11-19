# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""``chaotic.json``: Chaotic-only configuration (stdlib only).

Validated merge: ``update(values)`` accepts a nested partial dict, checks every leaf
against ``SCHEMA`` and raises ``ConfigError`` naming the offending key.  Writes are
atomic and serialized with a lock file.
"""
from __future__ import annotations

import copy
from typing import Any

from . import paths, theme as theme_mod
from .fsutil import atomic_write_json, file_lock, read_json

DEFAULTS: dict[str, Any] = {
    "dry_run": False,
    "keep_auto_refresh": True,
    "watchdog": True,
    "codex_telemetry": True,
    "attention_frames": True,
    "private_python": "auto",
    "refresh": {
        # scheduled: every target follows its cadence (live targets: live_interval_sec)
        # fast:      re-render as soon as the previous transfer finished (identical
        #            frames are skipped), for live dashboards and future E-Ink games
        "mode": "scheduled",
        "live_interval_sec": 60,
        "in_game_interval_sec": 60,
        "fast_min_gap_sec": 0,
        "fast_skip_identical": True,
        # keep one BLE link open between frames.  OFF: the JSAUX firmware only APPLIES a
        # frame to the glass when the BLE link disconnects (observed on hardware 2026-11-14: with
        # the link held open, frames arrived but the panel sat still until idle close).
        "keep_connected": False,
        # display-data packets as write-without-response, fast_send_gap_ms apart (~13 s -> ~7 s
        # per update). OFF by default: with back-to-back frames it coincided with the panel
        # darkening/ghosting (2026-11-14); re-validate under the refresh-settle guard first.
        "fast_send": False,
        "fast_send_gap_ms": 3,
        "keep_connected_idle_sec": 75,
    },
    "agent": {
        "badge": True,
        "badge_position": "status",   # compact pill left of the battery icon
        "takeover": "off",            # badge only.  "auto" = upstream takeover
        "min_push_interval_sec": 20,
        "agent_screen_interval_sec": 45,
        "idle_timeout_sec": 900,
        "done_badge_sec": 300,
        "post_stop_quiet_sec": 120,
        "show_tool_names": True,
        "show_prompt_excerpt": False,
    },
    "branding": {
        "mark": True,     # small "CHAOTIC" mark top-left on every frame
        "splash": True,   # Chaotic splash frame when the daemon takes the panel
    },
    "ui": {
        # look of the menu and the photo album manager (never the panel content).
        # Gaming Mode always uses dark; "system" follows the desktop colour scheme.
        # The shared Chaotic theme file wins; this copy is the fallback, else dark (see theme.py).
        "theme": "dark",
    },
    "active_screen": None,
    "screen_options": {},
    "previous_target": None,
    "game_policy": {"mode": "off", "restore": True},
    "game_exclude_appids": [],
    "attention_shown": {},
}


def _choice(*values):
    return ("choice", values)


def _int(lo, hi, step=1):
    return ("int", lo, hi, step)


SCHEMA: dict[str, Any] = {
    "dry_run": "bool", "keep_auto_refresh": "bool", "watchdog": "bool", "codex_telemetry": "bool",
    "attention_frames": "bool", "private_python": _choice("auto", "off"),
    "refresh": {"mode": _choice("scheduled", "fast"), "live_interval_sec": _int(10, 3600),
                "in_game_interval_sec": _int(10, 3600), "fast_min_gap_sec": _int(0, 600),
                "fast_skip_identical": "bool", "keep_connected": "bool", "keep_connected_idle_sec": _int(15, 3600),
                "fast_send": "bool", "fast_send_gap_ms": _int(0, 50)},
    "agent": {"badge": "bool", "badge_position": _choice("status", "top-left", "top-right", "bottom-left", "bottom-right"),
              "takeover": _choice("off", "auto"), "min_push_interval_sec": _int(0, 600),
              "agent_screen_interval_sec": _int(10, 3600), "idle_timeout_sec": _int(60, 86400),
              "done_badge_sec": _int(0, 86400), "post_stop_quiet_sec": _int(0, 3600),
              "show_tool_names": "bool", "show_prompt_excerpt": "bool"},
    "branding": {"mark": "bool", "splash": "bool"},
    "ui": {"theme": _choice("dark", "light", "system")},
    "active_screen": "str_or_none", "screen_options": "dict", "previous_target": "dict_or_none",
    "game_policy": {"mode": _choice("off", "game_time"), "restore": "bool"},
    "game_exclude_appids": "list", "attention_shown": "dict",
}
INTERNAL_KEYS = ("active_screen", "screen_options", "previous_target", "attention_shown")


class ConfigError(ValueError):
    pass


def _check(path: str, rule, value):
    if isinstance(rule, dict):
        if not isinstance(value, dict):
            raise ConfigError(f"{path}: expected an object")
        for key, sub in value.items():
            if key not in rule:
                raise ConfigError(f"{path}.{key}: unknown key")
            _check(f"{path}.{key}", rule[key], sub)
        return
    if rule == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"{path}: expected true/false")
    elif rule == "str_or_none":
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"{path}: expected a string or null")
    elif rule == "dict":
        if not isinstance(value, dict):
            raise ConfigError(f"{path}: expected an object")
    elif rule == "dict_or_none":
        if value is not None and not isinstance(value, dict):
            raise ConfigError(f"{path}: expected an object or null")
    elif rule == "list":
        if not isinstance(value, list):
            raise ConfigError(f"{path}: expected a list")
    elif rule[0] == "choice":
        if value not in rule[1]:
            raise ConfigError(f"{path}: must be one of {', '.join(map(str, rule[1]))}")
    elif rule[0] == "int":
        _, lo, hi, step = rule
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi or (value - lo) % step:
            raise ConfigError(f"{path}: expected an integer {lo}..{hi}")


def _merge(base: dict, update: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict) and key not in ("screen_options", "previous_target", "attention_shown"):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def coerce_value(text: str):
    """CLI helper: ``k=v`` strings -> JSON-ish values."""
    import json
    lowered = text.strip().lower()
    if lowered in ("true", "on", "yes"):
        return True
    if lowered in ("false", "off", "no"):
        return False
    if lowered in ("null", "none"):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def dotted_to_nested(pairs: dict[str, Any]) -> dict:
    out: dict = {}
    for dotted, value in pairs.items():
        node = out
        parts = dotted.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return out


def load(*, theme: bool = True) -> dict:
    """The merged config.  ``theme=False`` skips the shared theme file (ui.theme is then the copy
    kept in chaotic.json): the daemon passes it on its event loop, where no theme file is read."""
    stored = read_json(paths.chaotic_config_file(), {}) or {}
    if not isinstance(stored, dict):
        stored = {}
    # unknown keys from newer versions are kept on disk but not surfaced
    known = {k: v for k, v in stored.items() if k in DEFAULTS}
    try:
        _check("config", SCHEMA, known)
        merged = _merge(DEFAULTS, known)
    except ConfigError:
        merged = copy.deepcopy(DEFAULTS)
        for key, value in known.items():
            try:
                _check(f"config.{key}", SCHEMA[key], value)
            except ConfigError:
                continue
            merged = _merge(merged, {key: value})
    # ui.theme shows the shared Chaotic theme (theme.py), so every reader agrees
    if theme:
        merged["ui"] = {**merged["ui"], "theme": theme_mod.configured(stored)}
    return merged


def validate(values: dict) -> None:
    _check("config", SCHEMA, values)


def update(values: dict, *, allow_internal: bool = False, theme: bool = True) -> dict:
    if not isinstance(values, dict):
        raise ConfigError("values must be an object")
    if not allow_internal:
        bad = [k for k in values if k in INTERNAL_KEYS]
        if bad:
            raise ConfigError(f"{bad[0]} is managed by the daemon (use screens/rotation commands)")
    validate(values)
    with file_lock(paths.config_dir() / ".chaotic.lock", timeout=10):
        stored = read_json(paths.chaotic_config_file(), {}) or {}
        merged = _merge(stored if isinstance(stored, dict) else {}, values)
        atomic_write_json(paths.chaotic_config_file(), merged)
    name = (values.get("ui") or {}).get("theme")
    if name is not None:      # one look for every Chaotic app: write through to the shared file
        theme_mod.save_shared(name)
    return load(theme=theme)


def public_view(config: dict) -> dict:
    return {k: v for k, v in config.items() if k != "attention_shown"}
