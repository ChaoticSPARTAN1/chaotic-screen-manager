# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Portions derived from JSAUX-E-INK 1.2 (deaac85), MIT, Copyright (c) 2026 JSAUX; licence text in chaotic-eink/NOTICE.md
"""Running-game detection with a helper filter, the display-refresh-rate fallback, and
the cached game watcher used by the in-game refresh policy and game policy.

Never opened, by design: anything under ``$XDG_RUNTIME_DIR/gamescope-*`` stats
directories.  gamescope's stats FIFO is single-reader and already has a consumer; the
refresh-rate fallback uses read-only X queries only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from . import paths

HELPER_MARKERS = ("chaotic-eink", "chaotic-pixel", "chaotic_eink", "chaotic_pixel", "jsaux-eink",
                  "jsaux-matrix", "desktop_app.py")
GAME_POLL_SEC = 15.0
FPS_CACHE_SEC = 30.0
SUBPROCESS_TIMEOUT = 3

Runner = Callable[[list[str], dict | None], str]


def _run(argv: list[str], env: dict | None = None) -> str:
    return subprocess.check_output(argv, text=True, timeout=SUBPROCESS_TIMEOUT,
                                   stderr=subprocess.DEVNULL, env=env)


def _excluded_appids() -> set[str]:
    try:
        config = json.loads(paths.chaotic_config_file().read_text())
    except (OSError, ValueError):
        return set()
    out: set[str] = set()
    for raw in config.get("game_exclude_appids") or []:
        out.update(appid_forms(raw))
    return out


def appid_forms(raw) -> set[str]:
    """Unsigned 32-bit, signed 32-bit and 64-bit (``(id << 32) | 0x02000000``) spellings."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return {str(raw)}
    if value > 0xFFFFFFFF:
        unsigned = value >> 32          # 64-bit "rungameid" form
    else:
        unsigned = value & 0xFFFFFFFF   # signed or unsigned 32-bit
    signed = unsigned - (1 << 32) if unsigned & 0x80000000 else unsigned
    long_id = (unsigned << 32) | 0x02000000
    return {str(unsigned), str(signed), str(long_id), str(value)}


def is_helper_line(line: str) -> bool:
    return any(marker in line for marker in HELPER_MARKERS)


def find_running_game(main, *, steam_root: Optional[Path] = None, runner: Runner | None = None,
                      excluded: set[str] | None = None) -> Optional[dict]:
    """Upstream's three stages with every candidate filtered (helpers and excluded ids)."""
    run = runner or _run
    excluded = _excluded_appids() if excluded is None else excluded
    root = steam_root or (Path.home() / ".local/share/Steam")
    try:
        out = run(["pgrep", "-a", "-f", "SteamLaunch AppId="], None)
        for line in out.splitlines():
            match = re.match(r"^(\d+)\s+.*?SteamLaunch AppId=(\d+)", line)
            if not match or is_helper_line(line):
                continue
            pid_text, app_id = match.groups()
            if app_id in excluded:
                continue
            common = re.findall(r"steamapps/common/([^/'\"]+)", line)
            return {"app_id": app_id, "session_min": main._process_session_minutes(int(pid_text)),
                    "game_dir": common[-1] if common else ""}
    except Exception:  # noqa: BLE001 -- pgrep exits 1 when nothing matches
        pass
    try:
        out = run(["pgrep", "-a", "-f", "steamapps/common/"], None)
        for line in out.splitlines():
            match = re.match(r"^(\d+)\s+.*", line)
            common = re.findall(r"steamapps/common/([^/'\"]+)", line)
            if not match or not common or is_helper_line(line):
                continue
            game_dir = common[-1]
            app_id = main._steam_app_id_for_game_dir(game_dir, root)
            if app_id and app_id in excluded:
                continue
            return {"app_id": app_id, "session_min": main._process_session_minutes(int(match.group(1))),
                    "game_dir": game_dir}
    except Exception:  # noqa: BLE001
        pass
    try:
        parsed = main._parse_gameprocess_log((root / "logs/gameprocess_log.txt").read_text(errors="ignore"))
    except Exception:  # noqa: BLE001
        return None
    if parsed and str(parsed.get("app_id")) in excluded:
        return None
    return parsed


# -- display refresh rate ("FPS" field) -------------------------------------------

class RefreshRateProbe:
    """Upstream first; then (only while gamescope-session is active) xrandr on :1, then
    ``xprop -root`` GAMESCOPE_* atoms on :0/:1.  Cached for 30 s with its source."""

    def __init__(self, upstream: Callable[[], Optional[int]], *, runner: Runner | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.upstream = upstream
        self.run = runner or _run
        self.clock = clock
        self.value: Optional[int] = None
        self.source: str = "none"
        self._at = -1e9
        self._session_active: Optional[bool] = None
        self._session_at = -1e9

    def gamescope_active(self) -> bool:
        now = self.clock()
        if self._session_active is None or now - self._session_at >= FPS_CACHE_SEC:
            try:
                out = self.run(["systemctl", "--user", "is-active", "gamescope-session.service"], None)
            except subprocess.CalledProcessError as error:
                out = error.output or ""
            except Exception:  # noqa: BLE001
                out = ""
            self._session_active = out.strip() == "active"
            self._session_at = now
        return bool(self._session_active)

    @staticmethod
    def _x_env(display: str) -> dict:
        env = os.environ.copy()
        env["DISPLAY"] = display
        runtime = Path(f"/run/user/{os.getuid()}")
        if not env.get("XAUTHORITY"):
            try:
                env["XAUTHORITY"] = str(max(runtime.glob("xauth_*"), key=lambda p: p.stat().st_mtime))
            except ValueError:
                pass
        return env

    @staticmethod
    def parse_xprop(output: str) -> Optional[int]:
        for line in output.splitlines():
            if not line.startswith("GAMESCOPE"):
                continue
            name = line.split("(", 1)[0].upper()
            if "REFRESH" not in name and "FPS" not in name:
                continue
            match = re.search(r"=\s*([0-9]+(?:\.[0-9]+)?)", line)
            if match:
                value = float(match.group(1))
                if value > 1000:  # some atoms carry mHz
                    value /= 1000.0
                if 10 <= value <= 500:
                    return int(value + 0.5)
        return None

    def read(self, main) -> Optional[int]:
        now = self.clock()
        if now - self._at < FPS_CACHE_SEC:
            return self.value
        value, source = None, "none"
        try:
            value = self.upstream()
        except Exception:  # noqa: BLE001
            value = None
        if value is not None:
            source = "upstream"
        elif self.gamescope_active():
            try:
                value = main._parse_active_refresh_rate(self.run(["xrandr", "--current"], self._x_env(":1")))
            except Exception:  # noqa: BLE001
                value = None
            if value is not None:
                source = "xrandr:1"
            else:
                for display in (":0", ":1"):
                    try:
                        value = self.parse_xprop(self.run(["xprop", "-root"], self._x_env(display)))
                    except Exception:  # noqa: BLE001
                        value = None
                    if value is not None:
                        source = "xprop"
                        break
        self.value, self.source, self._at = value, source, now
        return value


_FPS: Optional[RefreshRateProbe] = None
PIXEL_PERF_URL = "http://127.0.0.1:39152/v1/op/performance_get"   # carries fps + fps_source
_PIXEL_FPS = {"at": -1e9, "value": None, "source": ""}
PIXEL_GAME_SOURCES = ("x_present", "mangohud", "gamescope_control")   # measured game FPS only


def pixel_game_fps(fetch: Callable[[], Optional[dict]] | None = None, clock: Callable[[], float] = time.monotonic,
                   ttl: float = 5.0) -> Optional[int]:
    """In-game FPS measured by Chaotic Pixel (MangoHud, gamescope frame timing in Gaming Mode, or X
    Present), if it is installed and a game is running; None otherwise (the Pixel's "display" refresh
    rate and "none" are not game FPS).  Local HTTP only, 1 s timeout, cached ``ttl`` seconds; the
    E-Ink never depends on the Pixel being present."""
    now = clock()
    if now - _PIXEL_FPS["at"] < ttl:
        return _PIXEL_FPS["value"]
    data = None
    try:
        data = fetch() if fetch else _fetch_pixel_status()
    except Exception:  # noqa: BLE001
        data = None
    value, source = None, ""
    if isinstance(data, dict) and data.get("fps_source") in PIXEL_GAME_SOURCES and data.get("fps") is not None:
        try:
            value, source = min(999, int(round(float(data["fps"])))), "pixel:" + str(data["fps_source"])
        except (TypeError, ValueError):
            value = None
    _PIXEL_FPS.update(at=now, value=value, source=source)
    return value


def _fetch_pixel_status() -> Optional[dict]:
    import urllib.request
    request = urllib.request.Request(PIXEL_PERF_URL, data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=1.0) as response:  # noqa: S310 loopback
        return json.loads(response.read())


def fps_source() -> str:
    if _PIXEL_FPS["value"] is not None:
        return _PIXEL_FPS["source"]
    return _FPS.source if _FPS else "none"


def install(main) -> None:
    """Rebind ``_find_running_steam_game``, ``get_deck_status`` and ``_read_display_refresh_rate``."""
    global _FPS
    original_deck_status = main.get_deck_status
    original_refresh = main._read_display_refresh_rate

    def _find_running_steam_game(steam_root: Optional[Path] = None):
        return find_running_game(main, steam_root=steam_root)

    def get_deck_status() -> dict:
        status = original_deck_status()
        running = main._find_running_steam_game()
        status["current_game"] = ""
        if running:
            app_id = str(running.get("app_id") or "")
            name = ""
            try:
                name = main._read_steam_app_name(app_id, Path.home() / ".local/share/Steam") if app_id else ""
            except Exception:  # noqa: BLE001
                name = ""
            status["current_game"] = name or str(running.get("game_dir") or "") or (f"App {app_id}" if app_id else "")
        return status

    _FPS = RefreshRateProbe(original_refresh)

    def _read_display_refresh_rate():
        game_fps = pixel_game_fps()          # real in-game FPS when the Pixel is measuring a game
        return game_fps if game_fps is not None else _FPS.read(main)

    main._find_running_steam_game = _find_running_steam_game
    main.get_deck_status = get_deck_status
    main._read_display_refresh_rate = _read_display_refresh_rate


class GameWatch:
    """Polls the filtered detection every 15 s in a worker thread; never blocks callers."""

    def __init__(self, detect: Callable[[], Optional[dict]], *, interval: float = GAME_POLL_SEC):
        self.detect = detect
        self.interval = interval
        self.current: Optional[dict] = None
        self.updated_at = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._listeners: list[Callable[[Optional[dict], Optional[dict]], None]] = []

    def on_change(self, fn) -> None:
        self._listeners.append(fn)

    @property
    def in_game(self) -> bool:
        return self.current is not None

    def poll_once(self) -> Optional[dict]:
        try:
            found = self.detect()
        except Exception:  # noqa: BLE001
            found = None
        previous, self.current = self.current, found
        self.updated_at = time.time()
        key = lambda g: (g or {}).get("app_id") or (g or {}).get("game_dir")  # noqa: E731
        if key(previous) != key(found):
            for listener in list(self._listeners):
                try:
                    listener(previous, found)
                except Exception:  # noqa: BLE001
                    pass
        return found

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                self.poll_once()
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=loop, name="chaotic-game-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
