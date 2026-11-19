# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Screen registry: built-ins plus user plugins from ``~/.config/chaotic-pixel/screens``."""

from __future__ import annotations

from pathlib import Path

from ..data.registry import load_plugin_classes
from .album import AlbumScreen
from .base import Screen
from .clocks import ClockScreen, DashboardScreen, SystemScreen
from .content import AgentStatusScreen, BlankScreen, CodexQuotaScreen, CustomScreen, TextScreen
from .info import CountdownScreen, PlaytimeScreen, StopwatchScreen, WeatherScreen

BUILTIN_SCREENS: list[type[Screen]] = [
    DashboardScreen, SystemScreen, WeatherScreen, ClockScreen, PlaytimeScreen, CountdownScreen,
    StopwatchScreen, CustomScreen, AlbumScreen, CodexQuotaScreen, AgentStatusScreen, TextScreen, BlankScreen,
]

# stock module id -> our screen id (stock_surface_map and import_stock_settings use this)
STOCK_MODULES = {cls.stock_module: cls.id for cls in BUILTIN_SCREENS if cls.stock_module}


class ScreenRegistry:
    def __init__(self, user_dir: Path | None = None) -> None:
        self.user_dir = user_dir
        self.screens: dict[str, Screen] = {}
        self.load_errors: list[str] = []
        self.reload()

    def reload(self) -> list[str]:
        screens: dict[str, Screen] = {cls.id: cls() for cls in BUILTIN_SCREENS}
        errors: list[str] = []
        if self.user_dir:
            classes, errors = load_plugin_classes(self.user_dir, Screen, "cp_user_screen")
            for cls in classes:
                if not cls.id:
                    errors.append(f"{cls.__name__}: missing id")
                    continue
                if cls.id in screens and any(cls.id == b.id for b in BUILTIN_SCREENS):
                    errors.append(f"{cls.__name__}: id {cls.id!r} collides with a built-in screen")
                    continue
                try:
                    screens[cls.id] = cls()
                except Exception as exc:
                    errors.append(f"{cls.__name__}: {exc}")
        self.screens = screens
        self.load_errors = errors
        return errors

    def get(self, sid: str) -> Screen:
        if sid not in self.screens:
            raise KeyError(sid)
        return self.screens[sid]

    def ids(self) -> list[str]:
        return list(self.screens)

    def parity_ids(self) -> list[str]:
        return [s.id for s in self.screens.values() if s.parity]
