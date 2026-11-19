# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The panel's battery byte exactly as the firmware sent it, with where it came from.

Why: upstream clamps the byte to 0-100 and replaces a reported 0 with its last saved value (seeded
from the stock app), so the number on the panel cannot tell "full" from "unknown", and any byte
above 100 would be hidden.  The protocol carries no charging flag: stock JSAUX never shows the
charging bolt (``_normalise_display_battery_snapshot`` always says not charging) and neither do
we.  So far this firmware has only ever sent 90 or 100 (10 % steps), never 0 or above 100; the
raw log is what would show otherwise.  This module records the unclamped byte
(``data[marker + 10]``: payload[8] of the ``91 00`` QUERY_INFO frame) in ``state/battery.jsonl``
when it changes or every 10 minutes, with its source: ``query`` (the per-frame device-info reply)
or ``advert`` (the BLE advertisement).
No extra Bluetooth traffic: both values already arrive on their own.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import time
from pathlib import Path

from . import paths

KEEP = 2000
EVERY_SEC = 600
LOG = logging.getLogger("chaotic-eink.battery")
SOURCE: contextvars.ContextVar[str] = contextvars.ContextVar("battery_source", default="advert")
_last = {"raw": None, "at": 0.0}
_latest_query = {"raw": None, "at": 0.0}
UNKNOWN_FOR_SEC = 600
CHAOTIC_REDRAW_MODES = ("text",)


def note_query(raw: int, now: float | None = None) -> None:
    _latest_query.update(raw=raw, at=time.time() if now is None else now)


def unknown_now(now: float | None = None) -> bool:
    """True when the panel's most recent frame reply (within 10 min) reported battery 0: firmware
    'unknown'.  Upstream would keep showing an old cached value; we show '--' instead."""
    now = time.time() if now is None else now
    return _latest_query["raw"] == 0 and now - _latest_query["at"] < UNKNOWN_FOR_SEC


def history_file() -> Path:
    return paths.state_dir() / "battery.jsonl"


def raw_byte(data: bytes, cmd_query_info: int = 0x00) -> int | None:
    """payload[8] of the first ``91 <cmd>`` response frame, unclamped; None if absent."""
    marker = data.find(bytes([0x91, cmd_query_info]))
    if marker < 0 or len(data) < marker + 12:
        return None
    return data[marker + 10]


def record(raw: int, source: str, *, now: float | None = None, path: Path | None = None) -> bool:
    now = time.time() if now is None else now
    if raw == _last["raw"] and now - _last["at"] < EVERY_SEC:
        return False
    path = path or history_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = path.read_text().splitlines()[-(KEEP - 1):] if path.exists() else []
        lines.append(json.dumps({"t": round(now), "raw": raw, "source": source}))
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n")
        os.replace(tmp, path)
    except OSError:
        return False
    if raw != _last["raw"]:
        if raw == 0:
            LOG.warning("panel reported battery 0 (%s): firmware 'unknown'? upstream keeps showing its cached value",
                        source)
        elif raw > 100:
            LOG.info("panel reported battery byte %d (%s): above 100 (meaning unknown, never seen before); "
                     "shown as 100", raw, source)
    _last.update(raw=raw, at=now)
    return True


def summary(path: Path | None = None, last: int = 12) -> dict:
    path = path or history_file()
    rows = []
    try:
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue                       # a torn or hand-edited line never hides the rest
            if isinstance(row, dict) and isinstance(row.get("raw"), int):
                rows.append(row)
    except OSError:
        pass
    values = [r["raw"] for r in rows]
    return {"readings": len(rows), "last": rows[-last:], "min": min(values) if values else None,
            "max": max(values) if values else None, "zero_reported": 0 in values,
            "above_100_reported": any(v > 100 for v in values)}


def install(main) -> None:
    original = main._parse_device_info_payload

    def _parse_device_info_payload(raw):
        info = original(raw)
        if info is not None:
            byte = raw_byte(bytes(raw or b""), getattr(main, "CMD_QUERY_INFO", 0x00))
            if byte is not None:
                source = SOURCE.get()
                record(byte, source)
                if source == "query":
                    note_query(byte)
        return info
    main._parse_device_info_payload = _parse_device_info_payload

    original_snapshot = main._with_display_battery_snapshot

    def _with_display_battery_snapshot(data, percent, is_charging, updated_at=None):
        return original_snapshot(data, None if unknown_now() else percent, is_charging, updated_at)
    main._with_display_battery_snapshot = _with_display_battery_snapshot

    class _ModesWithChaoticScreens(frozenset):
        """Upstream redraws the battery after the frame's device-info reply only for these modes;
        Chaotic's own frames join in: its screens ('screen:<id>', the splash too) and pushed
        text ('text').  They carry the image without the battery in their render_payload, so the
        redraw only repaints the battery (ChaoticCore._render_bytes)."""
        def __contains__(self, mode):
            if isinstance(mode, str) and (mode.startswith("screen:") or mode in CHAOTIC_REDRAW_MODES):
                return True
            return frozenset.__contains__(self, mode)
    main.DISPLAY_BATTERY_RENDER_MODES = _ModesWithChaoticScreens(main.DISPLAY_BATTERY_RENDER_MODES)


def query_source():
    """Context manager: device-info parsed inside is labelled 'query' (else 'advert')."""
    class _Ctx:
        def __enter__(self):
            self.token = SOURCE.set("query")

        def __exit__(self, *exc):
            SOURCE.reset(self.token)
    return _Ctx()
