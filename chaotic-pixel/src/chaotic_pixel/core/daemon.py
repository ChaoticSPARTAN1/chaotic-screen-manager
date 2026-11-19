# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The daemon: wires config, providers, screens, scheduler, hardware, ownership and HTTP."""

from __future__ import annotations

import signal
import threading
import time

from .. import __version__
from ..data import procscan
from ..data.agents import AgentStore
from ..data.base import ProviderEnv
from ..data.codex_quota import CodexQuotaProvider
from ..data.fps import FpsProvider
from ..data.perf import PerfProvider
from ..data.registry import ProviderRegistry
from ..data.steam import SteamProvider
from ..data.weather import WeatherProvider
from ..paths import Paths
from ..screens.registry import ScreenRegistry
from . import doctor as doctor_mod
from . import log, sdnotify
from .assets import AssetStore
from .automation import Automation
from .config import Config
from .events import EventBus
from .hw import HardwareController
from .owner import OwnerManager
from .power import PowerMonitor
from .registry import REGISTRY
from .scheduler import Scheduler
from .spawn import Runner
from .timers import Timers

LOG = log.get("daemon")
BUILTIN_PROVIDERS = [PerfProvider, FpsProvider, SteamProvider, WeatherProvider, CodexQuotaProvider]


class App:
    def __init__(self, paths: Paths, runner=None, systemd=None, port_device: str | None = None,
                 power_monitor: bool = True, owner_kwargs: dict | None = None) -> None:
        self.paths = paths.ensure()
        self.runner = runner or Runner()
        self.registry = REGISTRY
        self.started_at = time.time()
        self.version = __version__
        self.config = Config(paths.config_file)
        self.events = EventBus()
        self.agents = AgentStore()
        self.timers = Timers(self.config)
        self.assets = AssetStore(paths, self.runner, lambda: self.config.settings)
        self.steam_override: dict | None = None
        self.sleeping = False
        self.owner = OwnerManager(paths, self.runner, systemd=systemd, port_device=port_device,
                                  **(owner_kwargs or {}))
        self.hw = HardwareController(self.owner.connector, lambda: self.config.settings, self.events)
        self.hw.power = bool(self.config.get("power", True))
        self.hw.brightness = int(self.config.get("brightness", 100))
        self.hw.supply_mode = self.config.get("supply_mode", "auto")
        self.hw.on_tick.append(self._lock_tick)
        self._last_lock_refresh = 0.0
        env = ProviderEnv(paths=paths, runner=self.runner, settings=lambda: self.config.settings,
                          events=self.events, app=self)
        self.providers = ProviderRegistry(env, BUILTIN_PROVIDERS, paths.user_providers_dir)
        self.screens = ScreenRegistry(paths.user_screens_dir)
        self.scheduler = Scheduler(self)
        self.hw.on_connected.append(self._splash_on_connect)
        self.automation_temp: tuple[str, dict] | None = None
        self.automation = Automation(lambda: self.config.get("automation") or {}, self._auto_activate,
                                     self._auto_brightness, self.active_screen, lambda: self.hw.brightness)
        self.power = PowerMonitor(self.runner, self.set_sleeping, self._on_shutdown) if power_monitor else None
        self._last_owner_check = 0.0
        self._last_conflict = None
        self._last_os_check = 0.0
        self.doctor_report: dict | None = None
        self._doctor_lock = threading.Lock()
        self.run_doctor_in_service = True
        self.http = None
        self.admin_token: str | None = None   # set by api.http.serve (core/admin_token.py)
        self._stop = threading.Event()

    # ---- screen state -------------------------------------------------------------------

    def _splash_on_connect(self) -> None:
        """Chaotic splash for a few seconds whenever the panel (re)connects."""
        b = self.config.get("branding") or {}
        if not b.get("splash", True):
            return
        from ..screens.content import splash_content
        self.scheduler.push_content(splash_content(), float(b.get("splash_s", 3)), "splash")
    def active_screen(self) -> tuple[str, dict]:
        if self.automation_temp:
            return self.automation_temp
        sid = self.config.get("screen.active") or "clock"
        params = (self.config.get("screen.params") or {}).get(sid, {})
        return sid, params

    def activate(self, sid: str, params: dict | None = None, persist: bool = True, manual: bool = True) -> None:
        if sid not in self.screens.screens:
            raise KeyError(sid)
        if params is not None:
            all_params = self.config.get("screen.params") or {}
            all_params[sid] = params
            self.config.set("screen.params", all_params, save=persist)
        if manual:
            self.automation.note_manual()
            self.automation_temp = None
        if persist:
            self.config.set("screen.active", sid)
        else:
            self.automation_temp = (sid, params if params is not None else
                                    (self.config.get("screen.params") or {}).get(sid, {}))
        self.scheduler.force()
        self.events.publish("screen", {"screen": sid, "persist": persist})

    def _auto_activate(self, sid: str, params: dict) -> None:
        if sid in self.screens.screens:
            self.automation_temp = (sid, params or {})
            self.scheduler.force()
            self.events.publish("automation", {"screen": sid})

    def _auto_brightness(self, pct: int) -> None:
        self.hw.set_brightness(pct)

    # ---- power / sleep -----------------------------------------------------------------------
    def set_sleeping(self, sleeping: bool) -> None:
        self.sleeping = sleeping
        self.hw.set_sleeping(sleeping)
        self.events.publish("power_state", {"sleeping": sleeping})

    def _on_shutdown(self) -> None:
        self.hw.set_sleeping(True)

    def _lock_tick(self) -> None:
        now = time.monotonic()
        if now - self._last_lock_refresh >= 10.0:
            self._last_lock_refresh = now
            self.owner.refresh_lock()

    # ---- periodic (1 Hz from the scheduler thread) ---------------------------------------------
    def slow_tick(self) -> None:
        self.providers.reap_idle()
        if self.config.get("automation.enabled"):
            self.providers.acquire("automation", ("steam",))
            st = self.providers.value("steam")
            self.automation.on_context(bool(st.get("running")), st.get("app_id"),
                                       self.owner.owner().get("owner") == "chaotic")
        else:
            self.providers.release("automation")
        now = time.monotonic()
        if now - self._last_owner_check >= 5.0:
            self._last_owner_check = now
            conflict = self.owner.check_conflict(self.hw.state.connected)
            if conflict != self._last_conflict:
                self._last_conflict = conflict
                self.events.publish("owner_conflict", {"conflict": conflict})
                if conflict:
                    LOG.warning("ownership conflict: %s", conflict)
                    self._notify_desktop(conflict)
        if now - self._last_os_check >= 60.0:
            self._last_os_check = now
            if doctor_mod.os_changed(self.paths):
                LOG.info("OS update detected (os-release changed): running the full doctor pass")
                self._doctor_async(full=True)
        sdnotify.watchdog()

    # ---- in-service doctor ----------------------------------------------------------------
    def _doctor_async(self, full: bool) -> None:
        if self.run_doctor_in_service:
            threading.Thread(target=self.run_doctor, args=(full,), name="doctor", daemon=True).start()

    def run_doctor(self, full: bool = False) -> dict | None:
        """doctor --quick at start, full after an OS update; heals only our own cheap files (stale
        interpreter cache, stale BROKEN marker). The report goes to state/doctor.json and get_status."""
        if not self._doctor_lock.acquire(blocking=False):
            return self.doctor_report
        try:
            rep = doctor_mod.run(self.paths, self.runner, owner=self.owner, full=full, in_service=True,
                                 connected=self.hw.state.connected)
            healed = doctor_mod.heal(self.paths, self.runner, rep, network=False)
            healed = [h for h in healed if h["heal"] != "runtime_bootstrap_skipped"]
            if healed:
                rep["healed"] = healed
                LOG.info("doctor healed: %s", [h["heal"] for h in healed])
            for c in rep["critical"]:
                LOG.warning("doctor critical: %s: %s", c["id"], c["message"])
            self.doctor_report = rep
            self.events.publish("doctor", self.health_summary())
            return rep
        except Exception:
            LOG.exception("in-service doctor failed")
            return None
        finally:
            self._doctor_lock.release()

    def health_summary(self) -> dict:
        rep = self.doctor_report
        if not rep:
            return {"checked": False}
        return {"checked": True, "at": rep.get("at"), "summary": rep.get("summary"),
                "critical": [{"id": c["id"], "message": c["message"]} for c in rep.get("critical", [])],
                "warnings": [c["id"] for c in rep.get("warnings", [])]}

    def _notify_desktop(self, conflict: str) -> None:
        if self.paths.dev:
            return
        text = {"stock_reenabled": "A JSAUX install or update re-enabled the stock daemon. Chaotic Pixel still "
                                   "owns the panel. Open Chaotic Pixel to take over again or hand back.",
                "stock_holds_port_while_owner_chaotic": "The stock JSAUX daemon holds the panel although Chaotic "
                                                        "Pixel is the owner. Run: chaotic-pixel takeover --confirm",
                "owner_chaotic_marker_invalid": "Chaotic Pixel's take-over marker is invalid; the panel is not "
                                                "driven. Run: chaotic-pixel takeover --confirm"}.get(conflict, conflict)
        if self.runner.which("notify-send"):
            self.runner.run(["notify-send", "-a", "Chaotic Pixel", "Chaotic Pixel", text], timeout=5)

    # ---- status ------------------------------------------------------------------------------------
    def status(self) -> dict:
        sid, params = self.active_screen()
        owner = self.owner.owner()
        return {"version": self.version, "owner": owner.get("owner"), "conflict": self.owner.conflict,
                "dev": self.paths.dev, **self.hw.snapshot(), "screen": sid, "params": params,
                "automation_active": self.automation_temp is not None,
                "view": self.scheduler.last_view, "uptime_s": round(time.time() - self.started_at),
                "unknown_tty_holders": procscan.summarize_unknown(self.owner.unknown_holders),
                "lock_events": self.owner.lock_events[-5:], "health": self.health_summary()}

    # ---- lifecycle ---------------------------------------------------------------------------------------
    def start(self, http: bool = True) -> None:
        from ..ops import load_all
        load_all()
        resumed = self.owner.resume_pending(self.hw)
        if resumed:
            LOG.info("finished an interrupted hand-back: %s", resumed.get("owner"))
        self.hw.start()
        self.scheduler.start()
        if self.power:
            self.power.start()
        if http:
            from ..api.http import serve
            self.http = serve(self)
        sdnotify.ready(f"owner={self.owner.owner().get('owner')}")
        self._doctor_async(full=doctor_mod.os_changed(self.paths))
        LOG.info("Chaotic Pixel %s started (dev=%s, port %s)", self.version, self.paths.dev, self.paths.port)

    def shutdown(self) -> None:
        sdnotify.stopping()
        self.scheduler.stop()
        if self.power:
            self.power.stop()
        self.hw.stop(blank=True, timeout=4.0)
        self.providers.stop_all()
        if self.http:
            self.http.shutdown()
            self.http.server_close()
            from . import admin_token
            admin_token.remove(self.paths, self.admin_token)
        self._stop.set()

    def run_forever(self) -> int:
        def on_term(signum, frame):
            threading.Thread(target=self.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, on_term)
        signal.signal(signal.SIGINT, on_term)
        self.start()
        stamp = self.paths.state_dir / "last-start-failed"
        for f in (stamp, self.paths.state_dir / "start-failures"):
            try:
                f.unlink()
            except FileNotFoundError:
                pass
        while not self._stop.wait(1.0):
            pass
        return 0


def main_daemon(port_device: str | None = None) -> int:
    paths = Paths.from_env()
    log.setup(paths.log_file)
    if port_device and not paths.dev:
        LOG.error("--port-device is only allowed for a dev instance (CHAOTIC_PIXEL_HOME)")
        return 2
    app = App(paths, port_device=port_device)
    return app.run_forever()

