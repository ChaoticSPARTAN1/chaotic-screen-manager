# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Time zones: 'system', IANA ids via zoneinfo, and fixed 'UTC+HH:MM' offsets."""

from __future__ import annotations

import datetime as dt
import re

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

_FIXED = re.compile(r"^(?:UTC|GMT)\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.I)

COMMON_ZONES = [
    "system", "America/Los_Angeles", "America/Denver", "America/Chicago", "America/New_York",
    "America/Anchorage", "Pacific/Honolulu", "America/Toronto", "America/Mexico_City", "America/Sao_Paulo",
    "Europe/London", "Europe/Paris", "Europe/Berlin", "Europe/Madrid", "Europe/Rome", "Europe/Moscow",
    "Africa/Cairo", "Asia/Dubai", "Asia/Kolkata", "Asia/Shanghai", "Asia/Tokyo", "Asia/Seoul",
    "Asia/Singapore", "Australia/Sydney", "Pacific/Auckland", "UTC",
]


def resolve_tz(spec: str | None, auto_dst: bool = True) -> dt.tzinfo | None:
    """Return a tzinfo; None means the system local zone."""
    if not spec or spec == "system":
        return None
    m = _FIXED.match(spec.strip())
    if m:
        sign = -1 if m.group(1) == "-" else 1
        minutes = int(m.group(2)) * 60 + int(m.group(3) or 0)
        return dt.timezone(sign * dt.timedelta(minutes=minutes), spec)
    if ZoneInfo is None:
        raise ValueError("zoneinfo unavailable")
    try:
        zone = ZoneInfo(spec)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone {spec!r}") from exc
    if not auto_dst:
        # standard-time offset only (stock 'autoDaylightSaving: false')
        jan = dt.datetime(2026, 1, 15, tzinfo=zone).utcoffset()
        jul = dt.datetime(2026, 7, 15, tzinfo=zone).utcoffset()
        return dt.timezone(min(jan, jul), spec)
    return zone


def validate_tz(spec: str) -> None:
    resolve_tz(spec)


def local_now(epoch: float, spec: str | None = "system", auto_dst: bool = True) -> dt.datetime:
    tz = resolve_tz(spec, auto_dst)
    if tz is None:
        return dt.datetime.fromtimestamp(epoch).astimezone()
    return dt.datetime.fromtimestamp(epoch, tz)


def zone_choices() -> list[str]:
    return list(COMMON_ZONES)


def all_zones() -> list[str]:
    try:
        return sorted(available_timezones())
    except Exception:  # pragma: no cover
        return list(COMMON_ZONES)
