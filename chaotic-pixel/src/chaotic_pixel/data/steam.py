# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Steam context: which game runs, its title, session time and total playtime.

Written for Chaotic; no code is copied from JSAUX. The behaviour follows the context
scan of the public JSAUX-PIXEL 1.2.0 decky-plugin/main.py (MIT): title from the app
manifest, total minutes from localconfig.vdf with a session baseline latched at session
start so the total never jumps when Steam rewrites localconfig.vdf mid-session. As stock
V1.3 does, it also looks in *every* library and reads non-Steam shortcut names from
shortcuts.vdf; context comes from /proc environ.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import vdf
from .base import Provider
from .procscan import canonical_app_id, find_games, pick_game, shortcut_id_of


class SteamLibrary:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def library_dirs(self) -> list[Path]:
        dirs = [self.root]
        lf = self.root / "steamapps" / "libraryfolders.vdf"
        try:
            data = vdf.loads_text(lf.read_text(errors="replace"))
            folders = vdf.get_ci(data, "libraryfolders", default={}) or {}
            for v in folders.values():
                p = v.get("path") if isinstance(v, dict) else v
                if p:
                    dirs.append(Path(p))
        except (OSError, ValueError):
            pass
        seen, out = set(), []
        for d in dirs:
            key = str(d).rstrip("/")
            if key not in seen:
                seen.add(key)
                out.append(d)
        return out

    def manifest_name(self, app_id: str) -> str | None:
        for lib in self.library_dirs():
            path = lib / "steamapps" / f"appmanifest_{app_id}.acf"
            try:
                data = vdf.loads_text(path.read_text(errors="replace"))
            except (OSError, ValueError):
                continue
            name = vdf.get_ci(data, "AppState", "name")
            if name:
                return name
        return None

    def installed_apps(self) -> list[dict]:
        out = []
        for lib in self.library_dirs():
            for path in sorted((lib / "steamapps").glob("appmanifest_*.acf")):
                try:
                    data = vdf.loads_text(path.read_text(errors="replace"))
                except (OSError, ValueError):
                    continue
                st = vdf.get_ci(data, "AppState", default={}) or {}
                if st.get("appid") and st.get("name"):
                    out.append({"app_id": st["appid"], "title": st["name"], "library": str(lib)})
        return out

    def userdata_configs(self) -> list[Path]:
        return sorted((self.root / "userdata").glob("*/config"))

    def shortcuts(self) -> list[dict]:
        out = []
        for cfg in self.userdata_configs():
            try:
                root = vdf.loads_binary((cfg / "shortcuts.vdf").read_bytes())
            except (OSError, ValueError):
                continue
            sc = root.get("shortcuts")
            if not isinstance(sc, vdf.BinNode):
                continue
            for _t, _k, entry in sc:
                if not isinstance(entry, vdf.BinNode):
                    continue
                appid = entry.get("appid")
                name = entry.get("AppName") or entry.get("appname")
                if appid is not None and name:
                    out.append({"shortcut_id": int(appid) & 0xFFFFFFFF, "title": name, "exe": entry.get("Exe")})
        return out

    def shortcut_name(self, shortcut_id: int) -> str | None:
        for s in self.shortcuts():
            if s["shortcut_id"] == shortcut_id:
                return s["title"]
        return None

    def playtime_minutes(self, app_ids: list[str]) -> int | None:
        best = None
        for cfg in self.userdata_configs():
            try:
                data = vdf.loads_text((cfg / "localconfig.vdf").read_text(errors="replace"))
            except (OSError, ValueError):
                continue
            apps = vdf.get_ci(data, "UserLocalConfigStore", "Software", "Valve", "Steam", "apps", default={}) or {}
            for aid in app_ids:
                entry = vdf.get_ci(apps, aid)
                if isinstance(entry, dict):
                    try:
                        val = int(vdf.get_ci(entry, "Playtime", default="0") or 0)
                    except ValueError:
                        continue
                    best = max(best or 0, val)
        return best

    def title_for(self, app_id: str, comm: str = "") -> tuple[str, str]:
        sid = shortcut_id_of(app_id)
        if sid is not None:
            name = self.shortcut_name(sid)
            if name:
                return name, "shortcuts.vdf"
        else:
            name = self.manifest_name(app_id)
            if name:
                return name, "appmanifest"
        if comm:
            return comm, "process"
        return "GAME", "fallback"


class SteamProvider(Provider):
    id = "steam"
    description = "Running Steam game, title, session and total playtime (stock V1.3 context logic)"
    poll_interval_s = 2.0
    snapshot_schema = {"running": "bool", "app_id": "str", "title": "str", "title_source": "str",
                       "session_started_at": "epoch|null", "session_minutes": "int", "total_minutes": "int|null",
                       "source": "process|override|none"}

    def __init__(self, proc: str = "/proc", steam_root: str | None = None) -> None:
        super().__init__()
        self.proc = proc
        self._root_override = steam_root
        self._session: dict | None = None
        self.last_title: str | None = None

    def library(self) -> SteamLibrary:
        root = self._root_override or (self.env.paths.steam_root() if self.env else Path.home() / ".local/share/Steam")
        return SteamLibrary(Path(root))

    def poll(self) -> dict:
        now = self.env.now() if self.env else time.time()
        override = getattr(getattr(self.env, "app", None), "steam_override", None) if self.env else None
        if override:
            return self._from_override(override, now)
        game = pick_game(find_games(self.proc), self.proc)
        if game is None:
            if self._session is not None:
                self.last_title = self._session["title"]
            self._session = None
            return {"running": False, "app_id": None, "title": None, "title_source": None,
                    "session_started_at": None, "session_minutes": 0, "total_minutes": None,
                    "last_title": self.last_title, "source": "none"}
        app_id = canonical_app_id(game.app_id, game.game_id)
        if self._session is None or self._session["app_id"] != app_id:
            lib = self.library()
            title, src = lib.title_for(app_id, game.comm)
            ids = [i for i in {app_id, game.app_id, game.game_id} if i and i != "0"]
            self._session = {"app_id": app_id, "title": title, "title_source": src, "started": now,
                             "baseline": lib.playtime_minutes(ids), "pid": game.pid}
        s = self._session
        minutes = int((now - s["started"]) // 60)
        total = None if s["baseline"] is None else s["baseline"] + minutes
        return {"running": True, "app_id": app_id, "title": s["title"], "title_source": s["title_source"],
                "session_started_at": s["started"], "session_minutes": minutes, "total_minutes": total,
                "baseline_minutes": s["baseline"], "pid": s["pid"], "comm": game.comm, "source": "process"}

    def _from_override(self, o: dict, now: float) -> dict:
        started = o.get("session_started_at") or now
        minutes = int(max(0, now - started) // 60)
        total = o.get("total_playtime_minutes")
        return {"running": bool(o.get("running", True)), "app_id": o.get("app_id"), "title": o.get("title") or "GAME",
                "title_source": "override", "session_started_at": started, "session_minutes": minutes,
                "total_minutes": None if total is None else int(total) + minutes, "source": "override"}
