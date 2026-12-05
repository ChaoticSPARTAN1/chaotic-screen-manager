# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Versioned config file with atomic writes, ``.bak`` fallback and schema-validated patches."""

from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path

from .fsutil import atomic_write
from .schema import SchemaError, obj, s_bool, s_enum, s_int, s_num, s_obj, s_str, validate

SCHEMA_VERSION = 1

UI_THEMES = ("dark", "light", "system")   # web UI / app window look; ui/theme.py resolves "system"

AMBIENT_EFFECTS = ("steady", "breathing", "gradient-7", "rainbow-flow", "running-light", "wave", "matrix-rain")

SETTINGS_SCHEMA = obj({
    "ui_theme": s_enum(list(UI_THEMES), "look of the web UI and app window: dark (default), light, or system "
                       "(follows the desktop colour scheme, else dark); shared by every Chaotic app through "
                       "~/.config/chaotic/theme.json, which wins and is written on change; Gaming Mode always "
                       "uses dark", default="dark"),
    "time_format": s_enum(["12h", "24h"], "clock format", default="12h"),
    "temperature_unit": s_enum(["celsius", "fahrenheit"], default="fahrenheit"),
    "measurement_system": s_enum(["metric", "imperial"], default="metric"),
    "timezone": s_str("'system', an IANA zone id, or UTC+HH:MM", default="system"),
    "auto_dst": s_bool(default=True),
    "weather_location": s_str("'Local' (by IP) or a city name", default="Local"),
    "do_not_disturb": s_bool("hold CPU/GPU/RAM unless they change by threshold_pp", default=True),
    "threshold_pp": s_int(minimum=0, maximum=50, default=6),
    "brightness_range": s_enum(["port", "full"], "scale brightness to USB port limits or use panel levels 0–100",
                               default="port"),
    "min_upload_interval_ms": s_int(minimum=250, maximum=60000, default=250),
    "safety": obj({
        "max_mean_static": s_int("static frames brighter than this mean channel are dimmed", minimum=16,
                                 maximum=255, default=160),
        "max_gif_bytes": s_int(minimum=1024, maximum=32768, default=32768),
    }, extra=False, default={}),
    "ambient": obj({
        "enabled": s_bool(default=False),
        "effect": s_enum(AMBIENT_EFFECTS, "only 'steady' is rendered for now", default="steady"),
        "intensity": s_int(minimum=0, maximum=100, default=85),
        "primary_color": s_str(default="#60a5fa"),
        "secondary_color": s_str(default="#34d399"),
        "speed": s_int(minimum=0, maximum=100, default=60),
    }, extra=False, default={}),
    "agent": obj({
        "overlay": s_enum(["badge", "off"], "agent activity is a small badge only (never a takeover)",
                          default="badge"),
        "done_badge_s": s_num(minimum=0, maximum=600, default=8),
        "error_badge_s": s_num(minimum=0, maximum=600, default=15),
        # sends the Codex login token to chatgpt.com to list conversation titles: opt-in (security)
        "codex_web_conversations": s_bool(default=False),
        "codex_path": s_str("absolute path of the codex binary to run; empty = auto", default=""),
    }, extra=False, default={}),
    "cycle_list": {"type": "array", "items": {"type": "string"}, "default": [],
                   "description": "screens screen_cycle steps through; empty = all built-in parity screens"},
    "metric_heat": s_enum(["gradient", "whole", "off"],
                          "CPU/GPU/RAM bars: cool colour, then warm -> hot toward 100 %", default="gradient"),
    "doctor_glyph": s_bool(default=True),
    "branding": obj({
        "splash": s_bool("show the Chaotic splash each time the daemon connects to the panel", default=True),
        "splash_s": s_num(minimum=1, maximum=10, default=3),
    }, extra=False, default={}),
}, extra=False)

# FPS sources the sampler may use (read on every poll; no restart).  Missing keys mean on.
FPS_SOURCES_SCHEMA = obj({
    "mangohud": s_bool("fresh MangoHud CSV log of the game", default=True),
    "gamescope_control": s_bool("gamescope per-app frame time (Gaming Mode only)", default=True),
    "x_present": s_bool("X Present frame notices on the game's windows", default=True),
}, extra=False, default={})

DEFAULT_CONFIG = {
    "version": SCHEMA_VERSION,
    "power": True,
    "brightness": 100,
    "supply_mode": "auto",
    "refresh_rate_override": 0,
    "fps_sources": {"mangohud": True, "gamescope_control": True, "x_present": True},
    "screen": {"active": "clock", "params": {}},
    "settings": {},
    "automation": {"enabled": False, "on_game_start": None, "on_game_exit": {"action": "restore_previous"},
                   "per_app": {}, "debounce_s": 5},
    "custom": {"asset": "rainbow_scroll"},
    "agent_quota_push": None,
}


def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def dotted_to_nested(patch: dict) -> dict:
    """Accept {'agent.overlay': 'off'} as well as {'agent': {'overlay': 'off'}}."""
    out: dict = {}
    for key, value in patch.items():
        parts = key.split(".")
        cur = out
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        if isinstance(value, dict) and isinstance(cur.get(parts[-1]), dict):
            cur[parts[-1]] = _deep_merge(cur[parts[-1]], value)
        else:
            cur[parts[-1]] = value
    return out


class Config:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock = threading.RLock()
        self.data = self._load()

    # ---- persistence ---------------------------------------------------------------
    def _load(self) -> dict:
        for candidate in (self.path, self.path.with_suffix(".json.bak")):
            try:
                raw = json.loads(candidate.read_text())
                if not isinstance(raw, dict):
                    raise ValueError("config is not an object")
                return self._normalize(raw)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, SchemaError):
                if candidate == self.path and self.path.exists():
                    broken = self.path.with_name(f"config.json.broken-{time.strftime('%Y%m%dT%H%M%S')}")
                    try:
                        self.path.rename(broken)
                    except OSError:
                        pass
                continue
        return self._normalize({})

    def _normalize(self, raw: dict) -> dict:
        data = _deep_merge(DEFAULT_CONFIG, raw)
        settings = data.get("settings") or {}
        if isinstance(settings, dict) and "brightness_range" in data:
            settings["brightness_range"] = data.pop("brightness_range")
        if isinstance(settings, dict) and settings.get("ui_theme", "dark") not in UI_THEMES:
            settings = {k: v for k, v in settings.items() if k != "ui_theme"}   # a bad look value -> dark, keep the rest
        data["settings"] = validate(SETTINGS_SCHEMA, settings)
        try:
            fs = data.get("fps_sources")
            data["fps_sources"] = validate(FPS_SOURCES_SCHEMA, fs if isinstance(fs, dict) else {})
        except SchemaError:            # a hand-edited bad value must not cost the whole config
            data["fps_sources"] = copy.deepcopy(DEFAULT_CONFIG["fps_sources"])
        data["version"] = SCHEMA_VERSION
        return data

    def save(self) -> None:
        with self.lock:
            text = json.dumps(self.export(), indent=2, sort_keys=True) + "\n"
            if self.path.exists():
                try:
                    atomic_write(self.path.with_suffix(".json.bak"), self.path.read_bytes())
                except OSError:
                    pass
            atomic_write(self.path, text)

    # ---- access ----------------------------------------------------------------------
    def get(self, key: str, default=None):
        with self.lock:
            cur = self.data
            for part in key.split("."):
                if not isinstance(cur, dict) or part not in cur:
                    return default
                cur = cur[part]
            return copy.deepcopy(cur)

    def set(self, key: str, value, save: bool = True) -> None:
        with self.lock:
            parts = key.split(".")
            cur = self.data
            for p in parts[:-1]:
                cur = cur.setdefault(p, {})
            cur[parts[-1]] = copy.deepcopy(value)
            if save:
                self.save()

    @property
    def settings(self) -> dict:
        return self.get("settings")

    def update_settings(self, patch: dict) -> dict:
        with self.lock:
            nested = dotted_to_nested(patch)
            merged = _deep_merge(self.data["settings"], nested)
            self.data["settings"] = validate(SETTINGS_SCHEMA, merged)
            self.save()
            return copy.deepcopy(self.data["settings"])

    def replace(self, new: dict) -> None:
        with self.lock:
            self.data = self._normalize(new)
            self.save()

    def export(self) -> dict:
        with self.lock:
            data = copy.deepcopy(self.data)
            # Older drivers preserve extra top-level keys but reject an unknown key inside settings.
            data["brightness_range"] = data["settings"].pop("brightness_range")
            return data
