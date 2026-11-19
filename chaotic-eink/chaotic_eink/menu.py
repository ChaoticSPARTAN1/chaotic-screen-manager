# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The Chaotic menu: a small, controller-navigable Tk window for Gaming Mode.

Stdlib + tkinter only (works when the wheel runtime is broken).  The page logic is a
display-free ``MenuModel`` (one vertical list per page, Enter = activate, Esc/B =
back); ``MenuView`` only draws it.  Controller input comes from upstream's unmodified
raw evdev readers with upstream's gating (focus, grab, mapped, <=250 ms, ``InputGate``);
if focus is never observable (gamescope), raw readers are not started at all and the
menu runs on key bindings (Steam Input keyboard template).
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from . import health, paths, theme
from .client import Client, DaemonUnavailable, RpcError

PHOTO_FRAME_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"})  # == upstream
STALE_MS = 250.0
FOCUS_PROBE_SEC = 3.0
PAGE_SIZE = 40
SCREENS = (("module_composite", "Dashboard", "send_dashboard", []), ("module_clock", "Clock", "send_clock", []),
           ("module_weather", "Weather", "send_weather", [0, 0]), ("module_performance", "Performance", "send_module", [2]),
           ("module_calendar", "Calendar", "send_module", [5]), ("module_game_time", "Game Time", "send_module", [1]),
           ("module_custom", "Photo", "send_module", [6]), ("module_agent", "Agent", "send_module", [7]))
REFRESH_CHOICES = ((60, "1 min (stock)"), (120, "2 min"), (300, "5 min"), (600, "10 min"), (1800, "30 min"),
                   (3600, "1 h"), (30, "30 s"), (15, "15 s"))
FAST_GAP_CHOICES = (0, 5, 15, 30, 60)   # fast mode: minimum seconds between frames
ALBUM_INTERVALS = ((60, "1 min"), (120, "2 min"), (300, "5 min"), (600, "10 min"), (1800, "30 min"),
                   (3600, "1 h"), (10800, "3 h"), (21600, "6 h"), (86400, "1 day"))
ALBUM_CAPTIONS = ("none", "caption", "date", "album")


@dataclass
class Row:
    label: str
    action: Optional[Callable[[], Any]] = None
    hint: str = ""


@dataclass
class Page:
    title: str
    build: Callable[[], list]
    cursor: int = 0
    rows: list = field(default_factory=list)


def upstream_import(name: str):
    root = str(Path(os.environ.get("CHAOTIC_EINK_UPSTREAM_DIR", "") or paths.upstream_dir()))
    if root not in sys.path:
        sys.path.append(root)
    return __import__(name)


class Labels:
    """Stock labels through upstream's desktop_i18n; Chaotic-only strings stay English."""

    def __init__(self, ui_language: str = "", home: Path | None = None):
        self.language = "en"
        try:
            i18n = upstream_import("desktop_i18n")
            self._i18n = i18n
            language = ui_language or i18n.resolve_language(i18n._persisted_steam_languages(home or Path.home()))
            self.language = language or "en"
        except Exception:  # noqa: BLE001 -- fall back to English everywhere
            self._i18n = None

    def get(self, key: str, default: str) -> str:
        if self._i18n is None:
            return default
        try:
            text = self._i18n.translate(key, self.language)
        except Exception:  # noqa: BLE001
            return default
        return default if text == key else text


def accept_raw_action(action: str, captured_ms: float, now_ms: float, *, focused: bool, grabbed: bool,
                      viewable: bool, gate) -> bool:
    """Upstream's gating for raw evdev input (it reports regardless of window focus)."""
    if not focused or grabbed or not viewable:
        return False
    if now_ms - captured_ms > STALE_MS:
        return False
    return gate.accept(action, captured_ms)


def drain(q: "queue.Queue") -> int:
    count = 0
    while True:
        try:
            q.get_nowait()
            count += 1
        except queue.Empty:
            return count


class MenuModel:
    def __init__(self, client: Client | None = None, *, runner: Callable[[Callable[[], Any]], None] | None = None,
                 labels: Labels | None = None, home: Path | None = None):
        self.client = client or Client(timeout=20)
        self.runner = runner or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.home = home or Path.home()
        self.status = ""
        self.stack: list[Page] = []
        self.labels = labels or Labels()
        self.confirm_delete: Optional[str] = None
        self.last_result: Any = None
        self._zones_cache: Optional[list] = None
        self.on_change: Callable[[], None] = lambda: None
        self.on_theme: Callable[[str], None] = lambda _name: None   # the view re-colours itself
        self.push(Page("Chaotic E-Ink", self.page_home))

    # -- plumbing -------------------------------------------------------------------
    @property
    def page(self) -> Page:
        return self.stack[-1]

    def push(self, page: Page) -> None:
        self.stack.append(page)
        self.reload()

    def back(self) -> bool:
        if len(self.stack) > 1:
            self.stack.pop()
            self.reload()
            return True
        return False

    def reload(self) -> None:
        page = self.page
        try:
            page.rows = page.build()
        except DaemonUnavailable:
            page.rows = [Row("Daemon not running: open 'Health' on the home page")]
        except RpcError as error:
            page.rows = [Row(f"Error: {error}")]
        page.cursor = max(0, min(page.cursor, len(page.rows) - 1))
        self.on_change()

    def move(self, delta: int) -> None:
        if self.page.rows:
            self.page.cursor = (self.page.cursor + delta) % len(self.page.rows)
            self.on_change()

    def activate(self) -> None:
        if not self.page.rows:
            return
        row = self.page.rows[self.page.cursor]
        if row.action is not None:
            row.action()
            self.on_change()

    def handle(self, action: str) -> bool:
        """Returns False when the menu should close."""
        if action == "up":
            self.move(-1)
        elif action == "down":
            self.move(1)
        elif action == "left":
            self.move(-10)
        elif action == "right":
            self.move(10)
        elif action == "activate":
            self.activate()
        elif action == "back":
            return self.back()
        return True

    def rpc(self, method: str, *args):
        return self.client.rpc(method, *args, timeout=30)

    def run(self, label: str, method: str, *args, then: Callable[[], None] | None = None) -> None:
        """Run an RPC as a daemon job off the UI thread; progress in the status line."""
        self.status = f"{label}…"

        def work():
            try:
                job = self.client.run_job(method, list(args), {}, wait_sec=180)
                self.last_result = job.get("result")
                ok = job.get("state") == "done" and job.get("result") is not False
                self.status = f"{label}: {'done' if ok else job.get('error') or job.get('state')}"
            except (DaemonUnavailable, RpcError) as error:
                self.status = f"{label}: {error}"
            if then:
                then()
            self.on_change()

        self.runner(work)

    def set_settings(self, label: str, values: dict, then=None) -> None:
        self.run(label, "save_settings", values, then=then)

    def nav(self, title: str, build: Callable[[], list]) -> Callable[[], None]:
        return lambda: self.push(Page(title, build))

    # -- pages ------------------------------------------------------------------------
    def page_home(self) -> list:
        rows = []
        try:
            info = self.client.health(timeout=3)
            state = "connected" if info.get("connected") else (info.get("connection_state") or "not connected")
            extra = " (standby)" if info.get("standby") else (" (dry-run)" if info.get("dry_run") else "")
            rows.append(Row(f"Owner: {info.get('owner')} · panel {state}{extra}"))
            for item in (info.get("health") or {}).get("attention", [])[:3]:
                rows.append(Row(f"! {item.get('message', '')[:70]}"))
        except DaemonUnavailable:
            rows.append(Row("Daemon not running"))
            for item in health.read().get("attention", [])[:3]:
                rows.append(Row(f"! {item.get('message', '')[:70]}"))
        rows += [
            Row(self.labels.get("control_refresh", "Refresh now"), lambda: self.run("Refresh", "refresh_now")),
            Row("Screens", self.nav("Screens", self.page_screens)),
            Row("Photo albums", self.nav("Photo albums", self.page_albums)),
            Row("Connection", self.nav("Connection", self.page_connection)),
            Row("Game Time mode", self.nav("Game Time mode", self.page_game_time)),
            Row("Rotation", self.nav("Rotation", self.page_rotation)),
            Row("Photo frame", self.nav("Photo frame", self.page_photo)),
            Row("Custom images", self.nav("Custom images", self.page_custom)),
            Row("Display options", self.nav("Display options", self.page_display)),
            Row("Settings", self.nav("Settings", self.page_settings)),
            Row("In-game options", self.nav("In-game options", self.page_in_game)),
            Row("Open full settings", self.open_full_app),
            Row("Close", lambda: setattr(self, "closing", True)),
        ]
        return rows

    def open_full_app(self) -> None:
        import subprocess
        subprocess.Popen([str(paths.wrapper_path("chaotic-eink-app"))], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.status = "opening the full app…"

    def page_screens(self) -> list:
        rows = [Row(self.labels.get(key, label), (lambda m=method, a=args, l=label: self.run(l, m, *a)))
                for key, label, method, args in SCREENS]
        for screen in self.rpc("chaotic_list_screens"):
            rows.append(Row(f"Chaotic: {screen['title']}",
                            lambda s=screen["id"]: self.run(f"Screen {s}", "chaotic_show_screen", s, {})))
        rows.append(Row("Leave Chaotic screen", lambda: self.run("Clear screen", "chaotic_clear_screen")))
        return rows

    def page_albums(self) -> list:
        rows = []
        for album in self.rpc("chaotic_album_list"):
            label = f"{album['name']}  ({album['visible']} photo{'s' if album['visible'] != 1 else ''})"
            rows.append(Row(label, lambda f=album["folder"], n=album["name"]: self.push(
                Page(n, lambda: self.page_album(f)))))
        if not rows:
            rows.append(Row("No albums yet: open the album manager to make one"))
        rows.append(Row("Open the photo album manager", self.open_album_manager))
        return rows

    def page_album(self, folder: str) -> list:
        data = self.rpc("chaotic_album_get", folder)
        st = data["settings"]
        interval = int(st.get("interval_sec", 300))
        nxt = next((v for v, _ in ALBUM_INTERVALS if v > interval), ALBUM_INTERVALS[0][0])
        label = dict(ALBUM_INTERVALS).get(interval, f"{interval // 60} min")
        order = st.get("order", "sequence")
        caption = st.get("caption", "none")
        nxt_caption = ALBUM_CAPTIONS[(ALBUM_CAPTIONS.index(caption) + 1) % len(ALBUM_CAPTIONS)] \
            if caption in ALBUM_CAPTIONS else "none"

        def setting(name, **values):
            return lambda: self.run(name, "chaotic_album_settings", folder, values, then=self.reload)
        return [
            Row("Show on the E-Ink", lambda: self.run("Show album", "chaotic_album_show", folder)),
            Row("Show on the Pixel too", lambda: self.run("Show album on Pixel", "chaotic_album_show_pixel", folder)),
            Row(f"Next photo every: {label} (change)", setting("Interval", interval_sec=nxt)),
            Row(f"Order: {'shuffle' if order == 'shuffle' else 'in order'} (toggle)",
                setting("Order", order="sequence" if order == "shuffle" else "shuffle")),
            Row(f"Caption: {caption} (change)", setting("Caption", caption=nxt_caption)),
            Row("Leave the album (back to the previous screen)", lambda: self.run("Clear screen", "chaotic_clear_screen")),
            Row("Edit photos in the album manager", lambda: self.open_album_manager(folder)),
        ]

    def open_album_manager(self, folder: str | None = None) -> None:
        import subprocess
        argv = [str(paths.wrapper_path("chaotic-eink-app")), "--albums"]
        subprocess.Popen(argv, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.status = "opening the photo album manager…"

    def page_connection(self) -> list:
        status = self.rpc("get_status")
        settings = self.rpc("get_settings")
        address = settings.get("device_address") or "-"
        age = ""
        transfer = status.get("last_transfer") or {}
        if transfer.get("completed_at"):
            age = f" · last frame {int(time.time() - transfer['completed_at'])}s ago"
        rows = [Row(f"{status.get('connection_state', '?')} · {status.get('device_name') or address} · "
                    f"battery {status.get('battery', '-')}{age}"),
                Row("Power On", lambda: self.run("Power on", "set_connection_enabled", True, then=self.reload)),
                Row("Power Off", lambda: self.run("Power off", "set_connection_enabled", False, then=self.reload))]
        if settings.get("device_address"):
            rows.append(Row("Reconnect", lambda: self.run("Reconnect", "connect", settings["device_address"])))
        rows.append(Row("Scan for panels", lambda: self.run("Scan", "scan", then=lambda: self.push(
            Page("Pick a panel", self.page_candidates)))))
        rows.append(Row("Disconnect", lambda: self.run("Disconnect", "disconnect", then=self.reload)))
        return rows

    def page_candidates(self) -> list:
        results = self.last_result if isinstance(self.last_result, list) else []
        rows = []
        for item in results:
            verified = " · verified 648x480" if item.get("width") == 648 else ""
            label = f"{item.get('name', '?')} {item.get('address')} rssi {item.get('rssi', '?')}{verified}"
            rows.append(Row(label, lambda a=item.get("address"): self.run("Connect", "connect", a)))
        return rows or [Row("No panel found; go back and scan again")]

    def page_game_time(self) -> list:
        current = self.rpc("get_settings").get("game_time_display_mode", "auto")
        def choose(mode):
            return lambda: self.set_settings(f"Game Time {mode}", {"game_time_display_mode": mode},
                                             then=lambda: self.run("Show Game Time", "send_module", 1))
        return [Row(("• " if current == m else "  ") + m.title(), choose(m)) for m in ("time", "poster", "auto")]

    def page_rotation(self) -> list:
        rotation = self.rpc("chaotic_get_rotation")
        minutes = rotation["minutes"]
        rows = [Row(f"Rotation: {'on' if rotation['enabled'] else 'off'} (toggle)",
                    lambda: self.run("Rotation", "chaotic_set_rotation", not rotation["enabled"], minutes, None, then=self.reload)),
                Row(f"Interval: {minutes} min (+5)",
                    lambda: self.run("Interval", "chaotic_set_rotation", rotation["enabled"], 5 + minutes % 60, None, then=self.reload))]
        current = {int(i.split(":")[1]) for i in rotation["items"]}
        names = {0: "Dashboard", 4: "Clock", 3: "Weather", 1: "Game Time", 2: "Performance", 5: "Calendar"}
        for module_id in (0, 4, 3, 1, 2, 5):
            def toggle(m=module_id):
                items = sorted(current ^ {m}) or [m]
                self.run("Rotation items", "chaotic_set_rotation", rotation["enabled"], minutes,
                         [f"module:{i}" for i in items], then=self.reload)
            rows.append(Row(f"[{'x' if module_id in current else ' '}] {names[module_id]}", toggle))
        return rows

    def page_photo(self) -> list:
        settings = self.rpc("get_settings")
        enabled = bool(settings.get("photo_frame_interval_enabled"))
        minutes = int(settings.get("photo_frame_interval_minutes") or 5)
        rows = [Row(f"Interval: {'on' if enabled else 'off'} (toggle)",
                    lambda: self.set_settings("Photo interval", {"photo_frame_interval_enabled": not enabled}, then=self.reload)),
                Row(f"Every {minutes} min (+1, wraps at 60)",
                    lambda: self.set_settings("Photo minutes", {"photo_frame_interval_minutes": minutes % 60 + 1}, then=self.reload)),
                Row("Next photo", lambda: self.run("Next photo", "send_next_photo_frame_file")),
                Row("Add photos…", lambda: self.push(Page("Add photos", lambda: self.page_files(self.home / "Pictures", "photo"))))]
        for item in self.rpc("list_photo_frame_files")[:PAGE_SIZE]:
            path = item.get("path")
            rows.append(Row(f"Show {item.get('name')}", lambda p=path: self.run(
                "Select photo", "set_photo_frame_selected_file", p, then=lambda: self.run("Show photo", "send_module", 6))))
            rows.append(Row(f"   exclude {item.get('name')}", lambda p=path: self.run("Exclude", "exclude_photo_frame_file", p,
                                                                                    then=self.reload)))
        return rows

    def page_custom(self) -> list:
        settings = self.rpc("get_settings")
        slideshow = bool(settings.get("custom_slideshow_enabled"))
        rows = [Row("Next image", lambda: self.run("Next image", "send_next_custom_file")),
                Row(f"Slideshow: {'on' if slideshow else 'off'} (toggle)",
                    lambda: self.run("Slideshow", "set_custom_slideshow_enabled", not slideshow, then=self.reload)),
                Row("Add image…", lambda: self.push(Page("Add image", lambda: self.page_files(self.home / "Pictures", "custom"))))]
        for item in self.rpc("list_custom_assets")[:PAGE_SIZE]:
            path = item.get("path")
            name = item.get("name") or Path(str(path)).name
            rows.append(Row(f"Show {name}", lambda p=path: self.run("Show image", "send_custom_file", p)))
            if self.confirm_delete == path:
                rows.append(Row(f"   CONFIRM delete {name}", lambda p=path: self._delete(p)))
            else:
                rows.append(Row(f"   delete {name}", lambda p=path: self._ask_delete(p)))
        return rows

    def _ask_delete(self, path: str) -> None:
        self.confirm_delete = path
        self.reload()

    def _delete(self, path: str) -> None:
        self.confirm_delete = None
        self.run("Delete", "delete_custom_asset", path, then=self.reload)

    def page_display(self) -> list:
        settings = self.rpc("get_settings")
        auto = bool(settings.get("auto_refresh"))
        multi = settings.get("display_mode") == "multi"
        return [Row(f"Layout: {'rotation' if multi else 'single screen'} (toggle)",
                    lambda: self.set_settings("Layout", {"display_mode": "single" if multi else "multi"}, then=self.reload)),
                Row(f"Auto refresh: {'on' if auto else 'off'} (toggle; off sticks)",
                    lambda: self.run("Auto refresh", "set_auto_refresh", not auto, then=self.reload))]

    def page_settings(self) -> list:
        settings = self.rpc("get_settings")
        fmt = str(settings.get("display_time_format") or "12")
        unit = settings.get("weather_temperature_unit", "celsius")
        dst = bool(settings.get("display_auto_dst", True))
        timeline = int(settings.get("timeline_sec") or 300)
        ui_theme = theme.normalize((self.rpc("chaotic_get_config").get("ui") or {}).get("theme"))
        gaming_note = " · Gaming Mode always uses dark" if theme.is_gaming_mode() else ""
        return [
            Row(f"Language: {settings.get('ui_language') or 'Steam language'}", self.nav("Language", self.page_language)),
            Row(f"Timezone: {settings.get('display_timezone') or 'System'}", self.nav("Timezone", self.page_tz_regions)),
            Row(f"Auto DST: {'on' if dst else 'off'} (toggle)",
                lambda: self.set_settings("Auto DST", {"display_auto_dst": not dst}, then=self.reload)),
            Row(f"Time format: {fmt}h (toggle)",
                lambda: self.set_settings("Time format", {"display_time_format": "24" if fmt == "12" else "12"}, then=self.reload)),
            Row(f"Weather unit: {'°C' if unit == 'celsius' else '°F'} (toggle)",
                lambda: self.set_settings("Unit", {"weather_temperature_unit": "fahrenheit" if unit == "celsius" else "celsius"},
                                          then=self.reload)),
            Row("Weather location", self.nav("Weather location", self.page_weather)),
            Row(f"Slide interval: {timeline // 60} min (+5)",
                lambda: self.run("Slide interval", "set_timeline_sec", 300 if timeline >= 3600 else timeline + 300, then=self.reload)),
            Row(f"Theme: {ui_theme} (dark / light / system){gaming_note}",
                lambda: self._set_theme(theme.next_theme(ui_theme))),
        ]

    def _set_theme(self, name: str) -> None:
        if theme.is_gaming_mode():
            # this window is always dark here; saving would change every desktop window unseen
            self.status = "Theme: Gaming Mode always uses dark; change the look on the desktop"
            self.on_change()
            return
        def applied():
            if isinstance(self.last_result, dict):
                self.on_theme(name)
            self.reload()
        self.run("Theme", "chaotic_set_config", {"ui": {"theme": name}}, then=applied)

    def page_language(self) -> list:
        languages = upstream_import("ui_languages").LANGUAGES
        rows = [Row("Steam language (default)", lambda: self.set_settings("Language", {"ui_language": ""}))]
        rows += [Row(name, lambda c=code: self.set_settings("Language", {"ui_language": c})) for code, name, _ in languages]
        return rows

    def _zones(self) -> list:
        if self._zones_cache is None:
            options = self.rpc("get_display_options")
            self._zones_cache = [z if isinstance(z, str) else (z.get("id") or z.get("value") or z.get("name"))
                                 for z in options.get("zones", [])]
        return [z for z in self._zones_cache if z]

    def page_tz_regions(self) -> list:
        regions = sorted({z.split("/", 1)[0] for z in self._zones() if "/" in z})
        rows = [Row("System", lambda: self.set_settings("Timezone", {"display_timezone": ""}))]
        rows += [Row(r, self.nav(r, lambda r=r: self.page_tz_zones(r))) for r in regions]
        return rows

    def page_tz_zones(self, region: str) -> list:
        return [Row(z.split("/", 1)[1], lambda z=z: self.set_settings("Timezone", {"display_timezone": z}))
                for z in self._zones() if z.startswith(region + "/")]

    def page_weather(self) -> list:
        settings = self.rpc("get_settings")
        rows = []
        try:
            ip = self.rpc("get_ip_location")
            rows.append(Row(f"Auto (detected: {ip.get('city') or '?'})",
                            lambda: self.set_settings("Weather auto", {"weather_location_mode": "auto"})))
        except RpcError:
            rows.append(Row("Auto", lambda: self.set_settings("Weather auto", {"weather_location_mode": "auto"})))
        for item in settings.get("weather_recent_locations") or []:
            rows.append(Row(f"Recent: {item.get('name')}", lambda i=item: self._pick_city(i)))
        options = self.client.rpc("get_weather_location_options", timeout=30)
        for country in options.get("countries", []):
            code = country.get("code") or country.get("country_code")
            rows.append(Row(country.get("label") or country.get("name") or code,
                            self.nav(str(code), lambda c=code: self.page_cities(c, 0))))
        return rows

    def page_cities(self, country: str, offset: int) -> list:
        options = self.client.rpc("get_weather_location_options", country, "", offset, PAGE_SIZE,
                                  self.labels.language, timeout=30)
        rows = [Row(item.get("label") or item.get("name"), lambda i=item: self._pick_city(i))
                for item in options.get("items", options.get("cities", []))]
        if options.get("next_offset") is not None:
            rows.append(Row("More…", self.nav(country, lambda: self.page_cities(country, options["next_offset"]))))
        return rows

    def _pick_city(self, item: dict) -> None:
        self.set_settings("Weather city", {"weather_location_mode": "manual", "weather_manual_location": item})

    def page_in_game(self) -> list:
        config = self.rpc("chaotic_get_config")
        policy = config.get("game_policy", {})
        refresh = config.get("refresh", {})
        agent = config.get("agent", {})
        on = policy.get("mode") == "game_time"
        rows = [Row(f"Game policy (Game Time while playing): {'on' if on else 'off'}",
                    lambda: self.run("Game policy", "chaotic_set_config", {"game_policy": {"mode": "off" if on else "game_time"}},
                                     then=self.reload)),
                Row(f"Refresh mode: {refresh.get('mode', 'scheduled')} (toggle fast)",
                    lambda: self.run("Refresh mode", "chaotic_set_refresh",
                                     "scheduled" if refresh.get("mode") == "fast" else "fast", then=self.reload)),
                Row(f"Fast mode minimum gap: {int(refresh.get('fast_min_gap_sec', 0) or 0)} s (cycle)",
                    lambda: self.run("Fast gap", "chaotic_set_refresh", "", 0, 0,
                                     self._next_gap(refresh.get("fast_min_gap_sec", 0)), then=self.reload)),
                Row(f"Agent badge: {'on' if agent.get('badge', True) else 'off'} (toggle)",
                    lambda: self.run("Badge", "chaotic_set_config", {"agent": {"badge": not agent.get("badge", True)}},
                                     then=self.reload))]
        for seconds, label in REFRESH_CHOICES:
            mark_live = "•" if refresh.get("live_interval_sec") == seconds else " "
            mark_game = "•" if refresh.get("in_game_interval_sec") == seconds else " "
            rows.append(Row(f"{mark_live} Refresh every {label}",
                            lambda s=seconds: self.run("Refresh", "chaotic_set_refresh", "", s, 0, then=self.reload)))
            rows.append(Row(f"{mark_game}   in game: every {label}",
                            lambda s=seconds: self.run("In-game refresh", "chaotic_set_refresh", "", 0, s, then=self.reload)))
        return rows

    @staticmethod
    def _next_gap(current) -> int:
        current = int(current or 0)
        later = [g for g in FAST_GAP_CHOICES if g > current]
        return later[0] if later else FAST_GAP_CHOICES[0]

    # -- file browser -------------------------------------------------------------------
    def page_files(self, directory: Path, purpose: str) -> list:
        directory = Path(directory)
        rows: list[Row] = []
        if purpose == "photo":
            rows.append(Row("Use this folder for the photo frame",
                            lambda: self.run("Photo folder", "set_photo_frame_folder", str(directory))))
        if directory.parent != directory:
            rows.append(Row("..", self._open_dir(directory.parent, purpose)))
        rows.append(Row("~ (home)", self._open_dir(self.home, purpose)))
        media = Path("/run/media") / os.environ.get("USER", "deck")
        if media.is_dir():
            for mount in sorted(p for p in media.iterdir() if p.is_dir()):
                rows.append(Row(f"[{mount.name}]", self._open_dir(mount, purpose)))
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name.casefold())
        except OSError:
            self.status = f"cannot open {directory}"
            return rows + [Row("cannot open")]
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue
            if is_dir:
                rows.append(Row(f"{entry.name}/", self._open_dir(Path(entry.path), purpose)))
            elif Path(entry.name).suffix.lower() in PHOTO_FRAME_IMAGE_EXTENSIONS:
                method = "import_photo_frame_asset" if purpose == "photo" else "import_custom_asset"
                rows.append(Row(entry.name, lambda p=entry.path, m=method: self.run(f"Import {Path(p).name}", m, p,
                                                                                     then=self.reload)))
        return rows

    def _open_dir(self, directory: Path, purpose: str) -> Callable[[], None]:
        def open_():
            try:
                os.scandir(directory).close()
            except OSError:
                self.status = f"cannot open {directory}"
                return
            self.stack[-1] = Page(f"{directory}", lambda: self.page_files(directory, purpose))
            self.reload()
        return open_


class MenuView:
    """Tk rendering + input.  Large type, one list, fullscreen under gamescope."""

    def __init__(self, model: MenuModel, theme_name: Optional[str] = None):
        import tkinter as tk
        import tkinter.font as tkfont
        self.tk = tk
        self.model = model
        self.root = tk.Tk(className="chaotic-eink")
        self.root.title("Chaotic E-Ink")
        self.gaming = theme.is_gaming_mode()     # gamescope: fullscreen, always dark
        if self.gaming:
            self.root.attributes("-fullscreen", True)
        else:
            self.root.geometry("1100x760")
        self.font = tkfont.Font(family="DejaVu Sans", size=22)
        self.title_font = tkfont.Font(family="DejaVu Sans", size=26, weight="bold")
        self.title = tk.Label(self.root, font=self.title_font, anchor="w")
        self.title.pack(fill="x", padx=24, pady=(18, 6))
        self.listbox = tk.Listbox(self.root, font=self.font, activestyle="none", highlightthickness=0, bd=0)
        self.listbox.pack(fill="both", expand=True, padx=24)
        self.status = tk.Label(self.root, font=self.font, anchor="w")
        self.status.pack(fill="x", padx=24, pady=10)
        self.theme = theme.resolve(theme_name, gaming=self.gaming)
        self.palette = theme.MENU_PALETTES[self.theme]
        for key, action in (("<Up>", "up"), ("<Down>", "down"), ("<Left>", "left"), ("<Right>", "right"),
                            ("<Return>", "activate"), ("<KP_Enter>", "activate"), ("<space>", "activate"),
                            ("<Escape>", "back"), ("<BackSpace>", "back")):
            self.root.bind(key, lambda _e, a=action: self.dispatch(a))
        self.listbox.bind("<<ListboxSelect>>", self._click)
        self.listbox.bind("<Double-Button-1>", lambda _e: self.dispatch("activate"))
        self.root.bind("<FocusOut>", lambda _e: self._focus_lost())
        model.on_change = lambda: self.root.after(0, self.render)
        model.on_theme = lambda name: self.root.after(0, lambda: self.apply_theme(name))
        self.raw_queue: "queue.Queue" = queue.Queue()
        self.readers: list = []
        self.gate = None
        self.input_mode = "probing"
        self._mapped_at = time.monotonic()
        self._paint()
        self.root.after(200, self._probe_focus)
        self.root.after(30, self._poll)

    def _click(self, _event) -> None:
        selection = self.listbox.curselection()
        if selection:
            self.model.page.cursor = selection[0]

    def dispatch(self, action: str) -> None:
        if not self.model.handle(action) or getattr(self.model, "closing", False):
            self.close()

    def apply_theme(self, name: Optional[str]) -> None:
        self.theme = theme.resolve(name, gaming=self.gaming)
        self.palette = theme.MENU_PALETTES[self.theme]
        self._paint()

    def _paint(self) -> None:
        p = self.palette
        self.root.configure(bg=p["bg"])
        self.title.configure(bg=p["bg"], fg=p["title_fg"])
        self.listbox.configure(bg=p["list_bg"], fg=p["list_fg"], selectbackground=p["select_bg"],
                               selectforeground=p["select_fg"])
        self.status.configure(bg=p["bg"], fg=p["status_fg"])
        self.render()

    def render(self) -> None:
        page = self.model.page
        self.title.config(text=page.title)
        self.listbox.delete(0, "end")
        for index, row in enumerate(page.rows):
            self.listbox.insert("end", row.label)
            if row.label.startswith("! "):
                self.listbox.itemconfigure(index, fg=self.palette["attention_fg"])
        if page.rows:
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(page.cursor)
            self.listbox.see(page.cursor)
        mode = {"raw": "controller", "keyboard": "keyboard mode", "probing": "…"}[self.input_mode]
        self.status.config(text=f"{self.model.status}   [{mode} · Enter select · Esc back]")

    def _focused(self) -> bool:
        try:
            return self.root.focus_displayof() is not None
        except Exception:  # noqa: BLE001
            return False

    def _probe_focus(self) -> None:
        if self._focused() and self.root.winfo_viewable():
            self._start_raw()
            return
        if time.monotonic() - self._mapped_at >= FOCUS_PROBE_SEC:
            self.input_mode = "keyboard"
            self._report_input()
            self.render()
            return
        self.root.after(200, self._probe_focus)

    def _start_raw(self) -> None:
        try:
            controller = upstream_import("desktop_controller")
            self.gate = controller.InputGate()
            for reader_cls in (controller.RawGamepadInput, controller.RawPuckInput):
                reader = reader_cls(self.raw_queue)
                reader.start()
                self.readers.append(reader)
            self.input_mode = "raw"
        except Exception:  # noqa: BLE001 -- keyboard bindings keep working
            self.input_mode = "keyboard"
        self._report_input()
        self.render()

    def _report_input(self) -> None:
        try:
            health.set_section("menu", {"menu_input": self.input_mode})
        except (OSError, TimeoutError):
            pass

    def _focus_lost(self) -> None:
        drain(self.raw_queue)
        if self.gate is not None:
            self.gate = type(self.gate)()

    def _poll(self) -> None:
        if self.gate is not None:
            now_ms = time.monotonic() * 1000.0
            focused = self._focused()
            try:
                grabbed = self.root.grab_current() is not None
            except Exception:  # noqa: BLE001
                grabbed = False
            viewable = bool(self.root.winfo_viewable())
            while True:
                try:
                    action, captured = self.raw_queue.get_nowait()
                except queue.Empty:
                    break
                if accept_raw_action(action, captured, now_ms, focused=focused, grabbed=grabbed,
                                     viewable=viewable, gate=self.gate):
                    self.dispatch(action)
            if not focused:
                self._focus_lost()
        self.root.after(30, self._poll)

    def close(self) -> None:
        for reader in self.readers:
            try:
                reader.close()
            except Exception:  # noqa: BLE001
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main(argv: list[str] | None = None) -> int:
    paths.repair_session_env()
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("chaotic-eink menu: tkinter is not available on this system", file=sys.stderr)
        health.raise_attention("tkinter_missing", "tkinter missing: the Chaotic menu cannot open", health.WARNING)
        return 1
    settings: dict = {}
    try:
        settings = Client(timeout=3).rpc("get_settings")
    except (DaemonUnavailable, RpcError):
        pass
    model = MenuModel(labels=Labels(settings.get("ui_language", "")))
    MenuView(model, theme.configured()).run()
    return 0
