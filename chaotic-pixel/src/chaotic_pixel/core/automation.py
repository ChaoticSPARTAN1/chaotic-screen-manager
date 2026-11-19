# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Game start/exit rules and per-app overrides (the Decky-free way to change the panel in-game).

Equivalent of the stock per-app profiles (profileForAppId / applyProfile). Rules never fire
while the owner is stock. A manual ``set_screen`` during a game wins until the game exits.
"""

from __future__ import annotations

import copy
import time

from .schema import obj, s_bool, s_num, s_obj

AUTOMATION_SCHEMA = obj({
    "enabled": s_bool(default=False),
    "on_game_start": {"type": ["object", "null"], "description": "{screen, params?, brightness?} or null = no change"},
    "on_game_exit": s_obj("{action: restore_previous|none} or {screen, params?}"),
    "per_app": s_obj("app id -> {screen, params?, brightness?}", additionalProperties={"type": "object"}),
    "debounce_s": s_num(minimum=0, maximum=120, default=5),
}, extra=False)


class Automation:
    def __init__(self, get_config, activate, set_brightness, current_screen, current_brightness,
                 clock=time.monotonic) -> None:
        self.get_config = get_config          # () -> automation dict
        self.activate = activate              # (screen, params) -> None   (non-persistent)
        self.set_brightness = set_brightness  # (pct) -> None              (non-persistent)
        self.current_screen = current_screen  # () -> (id, params)
        self.current_brightness = current_brightness
        self.clock = clock
        self.running = False
        self.app_id: str | None = None
        self.saved: dict | None = None
        self.manual_override = False
        self._exit_since: float | None = None
        self.log: list[dict] = []

    def rule_for(self, app_id: str | None) -> dict | None:
        cfg = self.get_config()
        per = cfg.get("per_app") or {}
        if app_id and str(app_id) in per:
            return per[str(app_id)]
        return cfg.get("on_game_start")

    def note_manual(self) -> None:
        if self.running:
            self.manual_override = True

    def _record(self, what: str, **kw) -> None:
        self.log.append({"at": time.time(), "what": what, **kw})
        del self.log[:-50]

    def _apply_rule(self, rule: dict | None) -> list[str]:
        actions = []
        if not rule:
            return actions
        if rule.get("screen"):
            self.activate(rule["screen"], copy.deepcopy(rule.get("params") or {}))
            actions.append(f"screen {rule['screen']}")
        if rule.get("brightness") is not None:
            self.set_brightness(int(rule["brightness"]))
            actions.append(f"brightness {rule['brightness']}")
        return actions

    def on_context(self, running: bool, app_id: str | None, owner_is_chaotic: bool = True) -> list[str]:
        cfg = self.get_config()
        if not cfg.get("enabled") or not owner_is_chaotic:
            self.running, self.app_id = running, app_id
            return []
        now = self.clock()
        if running:
            self._exit_since = None
            if not self.running or app_id != self.app_id:
                if not self.running:
                    sid, params = self.current_screen()
                    self.saved = {"screen": sid, "params": params, "brightness": self.current_brightness()}
                    self.manual_override = False
                self.running, self.app_id = True, app_id
                actions = self._apply_rule(self.rule_for(app_id))
                self._record("game_start", app_id=app_id, actions=actions)
                return actions
            return []
        if self.running:
            if self._exit_since is None:
                self._exit_since = now
            if now - self._exit_since < float(cfg.get("debounce_s", 5)):
                return []
            self.running, self.app_id, self._exit_since = False, None, None
            actions = []
            if not self.manual_override:
                ex = cfg.get("on_game_exit") or {"action": "restore_previous"}
                if ex.get("action") == "restore_previous" and self.saved:
                    self.activate(self.saved["screen"], self.saved["params"])
                    actions.append(f"restore {self.saved['screen']}")
                    if self.saved.get("brightness") is not None:
                        self.set_brightness(self.saved["brightness"])
                elif ex.get("screen"):
                    actions = self._apply_rule(ex)
            self.saved = None
            self.manual_override = False
            self._record("game_exit", actions=actions)
            return actions
        return []

    def test(self, app_id: str | None, running: bool) -> dict:
        cfg = self.get_config()
        if not cfg.get("enabled"):
            return {"would": [], "note": "automation is disabled"}
        if running:
            rule = self.rule_for(app_id)
            src = "per_app" if app_id and str(app_id) in (cfg.get("per_app") or {}) else "on_game_start"
            return {"would": rule, "source": src if rule else None}
        return {"would": cfg.get("on_game_exit") or {"action": "restore_previous"}, "source": "on_game_exit"}
