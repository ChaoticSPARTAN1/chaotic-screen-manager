# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Fixed inputs for golden renders, the contact sheet and the badge-slot overlap test."""

from __future__ import annotations

import datetime as dt

from ..core.config import SETTINGS_SCHEMA
from ..core.schema import validate
from ..screens.base import RenderContext

FIXED_NOW = dt.datetime(2026, 11, 14, 22, 42, 17, tzinfo=dt.timezone.utc).timestamp()

FIXED_DATA = {
    "perf": {"cpu": 23.4, "gpu": 87.0, "ram": 61.2, "cpu_cores": [10.0, 30.0]},
    "fps": {"fps": 58, "fps_source": "mangohud", "refresh_rate": 60.0},
    "weather": {"location": "Portland", "current": {"kind": "partly-cloudy", "word": "Partly cloudy",
                                                    "temp_c": 11.0, "humidity": 71, "wind_kmh": 14.0},
                "forecast": [{"date": "2026-11-15", "kind": "rain", "t_max_c": 12.0},
                             {"date": "2026-11-16", "kind": "cloudy", "t_max_c": 10.0},
                             {"date": "2026-11-17", "kind": "clear", "t_max_c": 14.0}]},
    "steam": {"running": True, "app_id": "1245620", "title": "Starlight Café™ Remix Deluxe",
              "session_minutes": 83, "total_minutes": 7420},
    "codex_quota": {"payload": {"conversations": 3, "primaryPercent": 72, "secondaryPercent": 41,
                                "tokensPrimary": "812K", "tokensSecondary": "14M"}},
}


class FixedTimers:
    def countdown_state(self, now):
        return {"running": True, "total": 600, "remaining": 263, "finished": False}

    def stopwatch_state(self, now):
        return {"running": True, "elapsed": 754, "scale": 1800}


class FixedApp:
    timers = FixedTimers()
    agents = None
    assets = None

    class config:  # noqa: N801 - tiny stand-in
        @staticmethod
        def get(key, default=None):
            return default


def fixed_context(screen, params=None, settings=None) -> RenderContext:
    s = validate(SETTINGS_SCHEMA, {"timezone": "UTC", **(settings or {})})
    return RenderContext(now=FIXED_NOW, settings=s, params=params or {}, data=FIXED_DATA, app=FixedApp(),
                         land_second=17)
