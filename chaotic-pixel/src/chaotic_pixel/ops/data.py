# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Data operations: performance, FPS debug, Steam context, weather, providers."""

from __future__ import annotations

import time

from ..core.registry import OpError, op
from ..core.schema import obj, s_bool, s_int, s_num, s_obj, s_str


def _fresh(app, pid: str, refresh: bool = False, wait: float = 1.5) -> dict:
    app.providers.acquire("op", (pid,))
    prov = app.providers.get(pid)
    if prov is None:
        raise OpError("unknown_provider", pid)
    if refresh or prov.snapshot()["value"] == {}:
        deadline = time.monotonic() + wait
        prov.refresh()
        while not prov.snapshot()["value"] and time.monotonic() < deadline:
            time.sleep(0.1)
            prov.refresh()
    app.providers.release("op", (pid,))
    return prov.snapshot()


@op("performance_get", "cpu, gpu, ram percent, fps, fps_source (mangohud|gamescope_control|x_present|display|"
    "none), refresh rate. Read-only and free to call (also offered to the E-Ink daemon).", read_only=True)
def performance_get(app, p):
    perf = _fresh(app, "perf")
    fps = _fresh(app, "fps")
    v, f = perf["value"], fps["value"]
    return {"cpu": v.get("cpu"), "gpu": v.get("gpu"), "ram": v.get("ram"), "cpu_cores": v.get("cpu_cores"),
            "fps": f.get("fps"), "fps_source": f.get("fps_source"), "fps_age_ms":
            None if fps["age_s"] is None else int(fps["age_s"] * 1000), "refresh_rate": f.get("refresh_rate"),
            "refresh_source": f.get("refresh_source")}


@op("fps_debug", "FPS sampler state: session (gamescope_mode, reason, wayland socket name), detected game (pid, "
    "app id, wire app id, id_source env|inherited|cgroup, renderer libs, candidates), gamescope focused-app atoms, "
    "sources (enabled, order, chosen: mangohud|gamescope_control|x_present|display|none), gamescope_control "
    "(socket check, versions, requests/replies/timeouts, frame time, fps, status), x_present (per-display "
    "attempts, windows, tree walk), mangohud reason, and the never-opened list.", read_only=True)
def fps_debug(app, p):
    _fresh(app, "fps", refresh=True)
    return {"debug": app.providers.get("fps").debug}


@op("steam_context_get", "Running game: app id, title (with its source), session start, session and total "
    "minutes. refresh=true forces a scan now (stock sync_context_now).", obj({"refresh": s_bool(default=False)}),
    read_only=True)
def steam_context_get(app, p):
    snap = _fresh(app, "steam", refresh=p["refresh"])
    return {**snap["value"], "age_s": snap["age_s"], "error": snap["error"]}


@op("steam_context_set", "Override the Steam context (for testing layouts or non-Steam apps); clear=true removes "
    "the override.", obj({"app_id": s_str(), "title": s_str(), "running": s_bool(), "session_started_at": s_num(),
                          "total_playtime_minutes": s_int(minimum=0), "clear": s_bool(default=False)}))
def steam_context_set(app, p):
    if p["clear"]:
        app.steam_override = None
    else:
        app.steam_override = {k: v for k, v in p.items() if k != "clear"}
        app.steam_override.setdefault("running", True)
        app.steam_override.setdefault("session_started_at", time.time())
    snap = _fresh(app, "steam", refresh=True)
    app.scheduler.force()
    return snap["value"]


@op("weather_get", "Current conditions and the next three city-local days, with sources and data age.",
    obj({"refresh": s_bool(default=False)}), read_only=True, open_world=True)
def weather_get(app, p):
    prov = app.providers.get("weather")
    if p["refresh"]:
        prov._cache.clear()
    snap = _fresh(app, "weather", refresh=p["refresh"], wait=0)
    return {**snap["value"], "age_s": snap["age_s"], "error": snap["error"]}


@op("weather_search", "Search cities (open-meteo geocoding): name, country, coordinates, time zone.",
    obj({"query": s_str(minLength=2), "limit": s_int(minimum=1, maximum=50, default=10)}, ["query"]),
    read_only=True, open_world=True)
def weather_search(app, p):
    prov = app.providers.get("weather")
    app.providers.acquire("op", ("weather",))
    try:
        return {"results": prov.search(p["query"], p["limit"])}
    except Exception as exc:
        raise OpError("weather_unavailable", str(exc)) from None
    finally:
        app.providers.release("op", ("weather",))


@op("list_providers", "Data providers: id, description, poll interval, running, consumers, snapshot schema, last "
    "error, whether data can be pushed.", read_only=True)
def list_providers(app, p):
    return {"providers": app.providers.describe(), "load_errors": app.providers.load_errors}


@op("provider_get", "Current snapshot of one provider (with age).", obj({"id": s_str(), "refresh": s_bool(default=False)},
                                                                         ["id"]), read_only=True)
def provider_get(app, p):
    if app.providers.get(p["id"]) is None:
        raise OpError("unknown_provider", p["id"])
    return _fresh(app, p["id"], refresh=p["refresh"])


@op("provider_push", "Feed data into a push-capable provider (e.g. a user provider with pushable = True).",
    obj({"id": s_str(), "data": s_obj()}, ["id", "data"]))
def provider_push(app, p):
    prov = app.providers.get(p["id"])
    if prov is None:
        raise OpError("unknown_provider", p["id"])
    try:
        prov.push(p["data"])
    except ValueError as exc:
        raise OpError("not_pushable", str(exc)) from None
    app.scheduler.force()
    return prov.snapshot()


@op("providers_reload", "Rescan built-in and user providers (~/.config/chaotic-pixel/providers).")
def providers_reload(app, p):
    errors = app.providers.reload()
    return {"providers": [d["id"] for d in app.providers.describe()], "load_errors": errors}


@op("steam_apps_list", "Installed games for the automation picker: app manifests from every Steam library plus "
    "non-Steam shortcuts (read-only).", read_only=True)
def steam_apps_list(app, p):
    prov = app.providers.get("steam")
    if prov.env is None:
        prov.env = app.providers.env
    lib = prov.library()
    apps = lib.installed_apps()
    for s in lib.shortcuts():
        apps.append({"app_id": str((s["shortcut_id"] << 32) | 0x02000000), "title": s["title"], "library": "shortcut"})
    return {"apps": sorted(apps, key=lambda a: a["title"].lower())}
