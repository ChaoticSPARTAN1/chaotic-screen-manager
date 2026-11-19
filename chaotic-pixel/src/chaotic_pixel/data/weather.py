# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Weather following stock V1.3 sources.

Local: wttr.in (``?format=j1``) for the area name, coordinates and *current* conditions,
then open-meteo daily forecast at those coordinates with ``timezone=auto``.
Named city: open-meteo geocoding, then open-meteo for current and daily; wttr.in/<city>
only as fallback for current conditions.
The forecast is always the three city-local days *after* today, joined by ISO date
(never by array position). Requests carry only the city name or coordinates.
"""

from __future__ import annotations

import datetime as dt

from .base import Provider

UA = "chaotic-pixel/0.1 (+local panel daemon)"

# code -> (icon kind, condition word). Words still need the parity check against the
# stock :39054 capture; kinds match release.json weatherKinds.
WMO = {
    0: ("clear", "Clear"), 1: ("partly-cloudy", "Mainly clear"), 2: ("partly-cloudy", "Partly cloudy"),
    3: ("cloudy", "Overcast"), 45: ("fog", "Fog"), 48: ("fog", "Rime fog"),
    51: ("rain", "Light drizzle"), 53: ("rain", "Drizzle"), 55: ("rain", "Heavy drizzle"),
    56: ("sleet", "Freezing drizzle"), 57: ("sleet", "Freezing drizzle"),
    61: ("rain", "Light rain"), 63: ("rain", "Rain"), 65: ("rain", "Heavy rain"),
    66: ("sleet", "Freezing rain"), 67: ("sleet", "Freezing rain"),
    71: ("snow", "Light snow"), 73: ("snow", "Snow"), 75: ("snow", "Heavy snow"), 77: ("snow", "Snow grains"),
    80: ("rain", "Showers"), 81: ("rain", "Showers"), 82: ("rain", "Heavy showers"),
    85: ("snow", "Snow showers"), 86: ("snow", "Snow showers"),
    95: ("thunder", "Thunderstorm"), 96: ("thunder", "Thunderstorm"), 99: ("thunder", "Thunderstorm"),
}

_WTTR_GROUPS = {
    ("clear", "Clear"): [113],
    ("partly-cloudy", "Partly cloudy"): [116],
    ("cloudy", "Cloudy"): [119],
    ("cloudy", "Overcast"): [122],
    ("fog", "Fog"): [143, 248, 260],
    ("rain", "Rain"): [176, 263, 266, 293, 296, 299, 302, 305, 308, 353, 356, 359],
    ("sleet", "Sleet"): [179, 182, 185, 281, 284, 311, 314, 317, 320, 350, 362, 365, 374, 377],
    ("snow", "Snow"): [227, 230, 323, 326, 329, 332, 335, 338, 368, 371, 392, 395],
    ("thunder", "Thunderstorm"): [200, 386, 389],
}
WTTR = {code: kw for kw, codes in _WTTR_GROUPS.items() for code in codes}


def classify(code, table: str) -> tuple[str, str]:
    try:
        c = int(code)
    except (TypeError, ValueError):
        return ("unknown", "Unknown")
    return (WMO if table == "wmo" else WTTR).get(c, ("unknown", "Unknown"))


def next_three_days(daily: dict, local_today: str) -> list[dict]:
    """Pick the 3 dates after ``local_today`` from an open-meteo daily block, by ISO date."""
    times = daily.get("time") or []
    out = []
    for i, day in enumerate(times):
        if day <= local_today:
            continue
        def at(key):
            arr = daily.get(key) or []
            return arr[i] if i < len(arr) else None
        kind, word = classify(at("weather_code") if "weather_code" in daily else at("weathercode"), "wmo")
        out.append({"date": day, "kind": kind, "word": word, "t_max_c": at("temperature_2m_max"),
                    "t_min_c": at("temperature_2m_min")})
        if len(out) == 3:
            break
    return out


def city_local_today(utc_offset_seconds: int, now: float) -> str:
    return (dt.datetime.fromtimestamp(now, dt.timezone.utc) + dt.timedelta(seconds=utc_offset_seconds)).date().isoformat()


class WeatherProvider(Provider):
    id = "weather"
    description = "Current conditions and the next three city-local days (wttr.in + open-meteo)"
    poll_interval_s = 300.0
    snapshot_schema = {"location": "str", "current": "{kind, word, temp_c, humidity, wind_kmh, code, source}",
                       "forecast": "[{date, kind, word, t_max_c, t_min_c}] x3"}
    CURRENT_TTL = 1800
    FORECAST_TTL = 3600

    def __init__(self) -> None:
        super().__init__()
        self._cache: dict = {}

    def _get(self, url, params=None):
        return self.env.http_get_json(url, params, {"User-Agent": UA, "Accept": "application/json"}, 15.0)

    def poll(self) -> dict | None:
        loc = (self.env.settings().get("weather_location") or "Local").strip()
        now = self.env.now()
        c = self._cache
        if c.get("loc") != loc:
            c.clear()
            c["loc"] = loc
        if not c.get("current") or now - c.get("current_at", 0) > self.CURRENT_TTL or not c.get("forecast") \
                or now - c.get("forecast_at", 0) > self.FORECAST_TTL:
            if loc.lower() == "local":
                self._fetch_local(now)
            else:
                self._fetch_city(loc, now)
        return {"location": c.get("label", loc), "setting": loc, "coords": c.get("coords"),
                "current": c.get("current"), "forecast": c.get("forecast") or [],
                "current_age_s": round(now - c["current_at"]) if c.get("current_at") else None,
                "forecast_age_s": round(now - c["forecast_at"]) if c.get("forecast_at") else None}

    def _fetch_local(self, now: float) -> None:
        c = self._cache
        w = self._get("https://wttr.in/", {"format": "j1"})
        area = (w.get("nearest_area") or [{}])[0]
        name = ((area.get("areaName") or [{}])[0]).get("value") or "Local"
        lat, lon = float(area.get("latitude", 0)), float(area.get("longitude", 0))
        cur = (w.get("current_condition") or [{}])[0]
        kind, word = classify(cur.get("weatherCode"), "wttr")
        c.update(label=name, coords=[lat, lon], current_at=now,
                 current={"kind": kind, "word": word, "code": cur.get("weatherCode"), "source": "wttr.in",
                          "temp_c": _f(cur.get("temp_C")), "humidity": _f(cur.get("humidity")),
                          "wind_kmh": _f(cur.get("windspeedKmph"))})
        self._fetch_forecast(lat, lon, now)

    def _fetch_city(self, city: str, now: float) -> None:
        c = self._cache
        g = self._get("https://geocoding-api.open-meteo.com/v1/search", {"name": city, "count": 1, "format": "json"})
        res = (g.get("results") or [])
        if not res:
            raise ValueError(f"city not found: {city}")
        r = res[0]
        lat, lon = r["latitude"], r["longitude"]
        c.update(label=r.get("name", city), coords=[lat, lon])
        try:
            m = self._get("https://api.open-meteo.com/v1/forecast", {
                "latitude": lat, "longitude": lon, "timezone": "auto",
                "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code"})
            cur = m.get("current") or {}
            kind, word = classify(cur.get("weather_code"), "wmo")
            c.update(current_at=now, current={"kind": kind, "word": word, "code": cur.get("weather_code"),
                                              "source": "open-meteo", "temp_c": cur.get("temperature_2m"),
                                              "humidity": cur.get("relative_humidity_2m"),
                                              "wind_kmh": cur.get("wind_speed_10m")})
        except Exception:
            w = self._get(f"https://wttr.in/{city}", {"format": "j1"})
            cur = (w.get("current_condition") or [{}])[0]
            kind, word = classify(cur.get("weatherCode"), "wttr")
            c.update(current_at=now, current={"kind": kind, "word": word, "code": cur.get("weatherCode"),
                                              "source": "wttr.in", "temp_c": _f(cur.get("temp_C")),
                                              "humidity": _f(cur.get("humidity")),
                                              "wind_kmh": _f(cur.get("windspeedKmph"))})
        self._fetch_forecast(lat, lon, now)

    def _fetch_forecast(self, lat: float, lon: float, now: float) -> None:
        m = self._get("https://api.open-meteo.com/v1/forecast", {
            "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 5,
            "daily": "weather_code,temperature_2m_max,temperature_2m_min"})
        today = city_local_today(int(m.get("utc_offset_seconds") or 0), now)
        self._cache.update(forecast=next_three_days(m.get("daily") or {}, today), forecast_at=now, city_today=today)

    def search(self, query: str, limit: int = 10) -> list[dict]:
        g = self._get("https://geocoding-api.open-meteo.com/v1/search",
                      {"name": query, "count": max(1, min(50, limit)), "format": "json"})
        return [{"name": r.get("name"), "country": r.get("country"), "admin1": r.get("admin1"),
                 "latitude": r.get("latitude"), "longitude": r.get("longitude"), "timezone": r.get("timezone")}
                for r in g.get("results") or []]


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def to_unit(temp_c, unit: str):
    if temp_c is None:
        return None
    return round(temp_c * 9 / 5 + 32) if unit == "fahrenheit" else round(temp_c)


def wind(kmh, system: str):
    if kmh is None:
        return None
    return (round(kmh / 1.609), "mph") if system == "imperial" else (round(kmh), "km/h")

