# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""FPS and display refresh rate.

Sources, in order (all non-consuming, each with an off-switch):
  1. ``mangohud``: a fresh (< 2 s) MangoHud CSV log belonging to the detected game process;
  2. ``gamescope_control`` (Gaming Mode only): gamescope's per-app frame time, asked over the
     gamescope Wayland socket (``gamescope_frames.py``); covers Vulkan/DXVK/VKD3D games that present
     to gamescope directly;
  3. ``x_present``: X Present "frame shown" notices on the game's windows (``xpresent.py``): native
     X11 and Proton/Wine games under XWayland in Desktop Mode, and OpenGL games under gamescope.
Desktop Mode uses 1 then 3; the gamescope sampler is stopped there and never connects.  In Gaming
Mode 2 and 3 run side by side and the first with a value wins.

While a game runs and no source delivers, FPS is ``None`` with ``fps_source: "none"`` (the panels
show "--"); it never shows the refresh rate as the game's FPS.  With no game, the display refresh
rate is shown (``fps_source: "display"``): override, else kscreen-doctor, else xrandr, else 60.

Off-switches: config ``fps_sources`` ({"mangohud", "gamescope_control", "x_present"}: bool, op
``set_fps_sources``, takes hold on the next poll), and for one process (``tools/fps_probe.py``, the
dev daemon) the environment: ``CHAOTIC_PIXEL_FPS_SOURCES=gamescope_control,x_present`` (an
allow-list that wins over config) and ``CHAOTIC_PIXEL_FPS_NO_GAMESCOPE=1``.

Never opened: the mangoapp SysV queue and the gamescope stats FIFO.
"""

from __future__ import annotations

import csv
import glob
import json
import os
import stat
import struct
import threading
import time

from . import procroot, procscan
from .base import Provider
from .gamescope_frames import GamescopeFrameSampler, resolve_named_socket, resolve_socket, wire_app_id
from .xpresent import PresentSampler, XConnection, XError, parse_display

MANGOHUD_DIRS = ("/tmp/MangoHud", "~/.mangologs")
FRESH_S = 2.0
SOURCES = ("mangohud", "gamescope_control", "x_present")
NEVER_OPENED = ["mangoapp SysV queue", "gamescope stats FIFO"]
FOCUS_ATOMS = ("GAMESCOPE_FOCUSED_APP_GFX", "GAMESCOPE_FOCUSED_APP", "STEAM_GAME")
FOCUS_EVERY_S = 5.0
SESSION_CACHE_S = 10.0
SESSION_UNITS = ("gamescope-session.service", "gamescope-session.target", "gamescope-session-plus@steam.service")
X11_DIR = "/tmp/.X11-unix"


def gamescope_mode(game_pid: int | None, proc: str = "/proc") -> tuple[bool, str, str | None, int | None]:
    """(in a gamescope session, reason, GAMESCOPE_WAYLAND_DISPLAY value, pid it was found on).
    Decided from the game's own process tree only: a socket file alone proves nothing (a stale
    gamescope-0 stays behind in Desktop Mode)."""
    unreadable = []
    if game_pid:
        for pid in [game_pid] + procscan.ancestors(game_pid, proc):
            name = procscan.read_environ(pid, proc).get("GAMESCOPE_WAYLAND_DISPLAY")
            if name:
                return True, f"GAMESCOPE_WAYLAND_DISPLAY on pid {pid}", name, pid
            if not procscan.environ_readable(pid, proc):
                unreadable.append(pid)
    reason = "no GAMESCOPE_WAYLAND_DISPLAY on the game or its ancestors"
    if unreadable:
        reason += f" (environ unreadable on pids {unreadable[:8]})"
    return False, reason, None, None


def gamescope_env_fallback(runtime_dir: str | None, reason: str) -> tuple[bool, str, str | None, int | None]:
    """Gaming Mode with the game tree's environ unreadable: take GAMESCOPE_WAYLAND_DISPLAY from
    ``$XDG_RUNTIME_DIR/gamescope-environment`` (written by the gamescope session, read by
    steam-launcher.service).  Only used when the user session is a gamescope one; the socket is
    still checked before any connect."""
    path = os.path.join(runtime_dir or "", "gamescope-environment")
    try:
        with open(path, errors="replace") as f:
            text = f.read(65536)
    except OSError as exc:
        return False, f"{reason}; {path}: {exc.strerror or exc}", None, None
    for line in text.splitlines():
        k, _, v = line.strip().partition("=")
        if k.strip() == "GAMESCOPE_WAYLAND_DISPLAY":
            v = v.strip().strip("'\"")
            if v:
                return True, f"{reason}; GAMESCOPE_WAYLAND_DISPLAY={v} from {path}", v, None
    return False, f"{reason}; no GAMESCOPE_WAYLAND_DISPLAY in {path}", None, None


def enabled_sources(config_value, environ=None) -> tuple[dict, dict]:
    """({source: enabled}, {source: why disabled}).  The environment wins over config."""
    environ = os.environ if environ is None else environ
    enabled = {k: True for k in SOURCES}
    why: dict = {}
    if isinstance(config_value, dict):
        for k in SOURCES:
            if config_value.get(k) is False:
                enabled[k], why[k] = False, "disabled (config)"
    allow = (environ.get("CHAOTIC_PIXEL_FPS_SOURCES") or "").strip()
    if allow:
        names = {x.strip() for x in allow.split(",") if x.strip()}
        for k in SOURCES:
            enabled[k] = k in names
            if enabled[k]:
                why.pop(k, None)
            else:
                why[k] = "disabled (env CHAOTIC_PIXEL_FPS_SOURCES)"
    if environ.get("CHAOTIC_PIXEL_FPS_NO_GAMESCOPE") == "1":
        enabled["gamescope_control"], why["gamescope_control"] = False, "disabled (env CHAOTIC_PIXEL_FPS_NO_GAMESCOPE)"
    return enabled, why


def xcred_candidates(game_pid: int | None, session_env: dict, proc: str = "/proc",
                     runtime_dir: str | None = None, gaming: bool = False, x11_dir: str = X11_DIR) -> list[dict]:
    """Ordered (DISPLAY, XAUTHORITY) candidates:
      1. the game's own DISPLAY (its XAUTHORITY read through /proc/<pid>/root); in Gaming Mode also
         that display without auth (gamescope's Xwayland runs without -auth);
      2. host-namespace ancestors' DISPLAY;
      3. Gaming Mode only: every /tmp/.X11-unix/X<n> owned by us or root, without auth;
      4. the systemd --user environment (may hold KDE's stale values in Gaming Mode, so it is late);
      5. Desktop Mode only: runtime xauth_* files."""
    out: list[dict] = []
    seen = set()

    def add(display, auth, source):
        if not display:
            return
        key = (display, auth)
        if key in seen:
            return
        seen.add(key)
        out.append({"display": display, "xauthority": auth, "source": source})

    if game_pid:
        env = procscan.read_environ(game_pid, proc)
        auth = env.get("XAUTHORITY")
        # the game's environment is untrusted.  Only an absolute path with no ".." is taken, and it
        # is not opened as a plain path: an absolute symlink inside the container would resolve on
        # the host.  procroot.read_file walks it from the container root without following links
        # (regular file of ours only) when the cookie is read.
        auth = procroot.RootedPath(f"{proc}/{game_pid}/root", auth) if procroot.valid_inner(auth) else None
        add(env.get("DISPLAY"), auth, "game process (via /proc/<pid>/root)")
        if gaming:
            add(env.get("DISPLAY"), None, "game process DISPLAY, no auth (gamescope Xwayland)")
    own_ns = procscan.mnt_ns("self", proc)
    if game_pid:
        for pid in procscan.ancestors(game_pid, proc):
            if procscan.mnt_ns(pid, proc) != own_ns:
                continue
            env = procscan.read_environ(pid, proc)
            add(env.get("DISPLAY"), env.get("XAUTHORITY"), f"host ancestor {pid} ({procscan.read_comm(pid, proc)})")
    if gaming:
        uid = os.getuid()
        try:
            names = sorted(os.listdir(x11_dir))
        except OSError:
            names = []
        for name in names:
            if not (name.startswith("X") and name[1:].isdigit()):
                continue
            try:
                if os.stat(os.path.join(x11_dir, name)).st_uid not in (uid, 0):
                    continue
            except OSError:
                continue
            add(f":{name[1:]}", None, f"{x11_dir}/{name}, no auth (Gaming Mode)")
    add(session_env.get("DISPLAY"), session_env.get("XAUTHORITY"), "systemd --user environment")
    if runtime_dir and not gaming:
        for f in sorted(glob.glob(os.path.join(runtime_dir, "xauth_*"))):
            add(session_env.get("DISPLAY") or ":0", f, "runtime xauth file")
    return out


def read_focus_atoms(display: str, xauthority: str | None, connect=None) -> dict:
    """GAMESCOPE_FOCUSED_APP_GFX / GAMESCOPE_FOCUSED_APP / STEAM_GAME on the root window (read-only).
    An atom gamescope never created reads as None."""
    conn = connect(display, xauthority) if connect else XConnection.open(display, xauthority, 0.5)
    try:
        out = {}
        for name in FOCUS_ATOMS:
            atom = conn.intern_atom(name, True)
            vals = conn.get_property_u32(conn.root, atom, 1) if atom else []
            out[name] = vals[0] if vals else None
        return out
    finally:
        conn.close()


def choose_wire_app_id(canonical: str, tree_ids: set, focus: dict) -> tuple[int | None, bool]:
    """(app id for the gamescope request, focused_mismatch).  The focused graphics app id is used
    when the game tree carries it; otherwise the tree's own id, and a differing focus is reported."""
    tree = wire_app_id(canonical)
    gfx = focus.get("GAMESCOPE_FOCUSED_APP_GFX") if focus else None
    if gfx and (gfx in tree_ids or tree is None):
        return gfx, False
    return tree, bool(gfx) and gfx != tree


def mangohud_dirs(game_env: dict, home: str) -> list[str]:
    dirs = [d.replace("~", home, 1) for d in MANGOHUD_DIRS]
    if game_env.get("MANGOHUD_LOG_DIR"):
        dirs.append(game_env["MANGOHUD_LOG_DIR"])
    cfg = game_env.get("MANGOHUD_CONFIG", "")
    for part in cfg.split(","):
        if part.strip().startswith("output_folder="):
            dirs.append(part.split("=", 1)[1].strip())
    dirs.append(os.path.join(home, ".local/state/chaotic-pixel/mangohud"))
    return dirs


def _csv_head_tail(path: str) -> tuple[list[str], list[str]]:
    """The first 4 and the last lines (last 8 KiB) of a MangoHud CSV.  The folders come from the
    game's environment and the shared /tmp, so the file is opened non-blocking and anything that is
    not a regular file (a FIFO, a device) is refused instead of blocking the poll."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"{path}: not a regular file")
        head = os.pread(fd, 4096, 0).decode(errors="replace").splitlines(keepends=True)[:4]
        tail = os.pread(fd, 8192, max(0, st.st_size - 8192)).decode(errors="replace").splitlines()
        return head, tail
    finally:
        os.close(fd)


def mangohud_fps(dirs: list[str], comm: str, now: float) -> tuple[float | None, str]:
    best = None
    for d in dirs:
        try:   # /tmp/MangoHud is shared /tmp space: only a folder of ours (or root's) is read
            if os.stat(d).st_uid not in (os.getuid(), 0):
                continue
        except OSError:
            continue
        for path in glob.glob(os.path.join(d, "*.csv")):
            base = os.path.basename(path)
            if comm and not base.lower().startswith(comm.lower()[:12]):
                continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if now - mtime <= FRESH_S and (best is None or mtime > best[0]):
                best = (mtime, path)
    if best is None:
        return None, "no fresh MangoHud CSV for the game process"
    try:
        head, tail = _csv_head_tail(best[1])
        header = next((h for h in head if h.lower().startswith("fps")), None)
        if header is None:
            return None, f"{best[1]}: no fps column"
        cols = next(csv.reader([header]))
        idx = cols.index("fps") if "fps" in cols else 0
        last = next(csv.reader([tail[-1]]))
        return float(last[idx]), f"mangohud:{best[1]}"
    except (OSError, ValueError, IndexError, StopIteration) as exc:
        return None, f"mangohud parse failed: {exc}"


def parse_kscreen(data: dict) -> float | None:
    for out in data.get("outputs", []):
        if not out.get("enabled"):
            continue
        cur = str(out.get("currentModeId"))
        for mode in out.get("modes", []):
            if str(mode.get("id")) == cur and mode.get("refreshRate"):
                return float(mode["refreshRate"])
    return None


def parse_xrandr(text: str) -> float | None:
    for line in text.splitlines():
        if "*" in line:
            for tok in line.split():
                if "*" in tok:
                    try:
                        return float(tok.rstrip("*+"))
                    except ValueError:
                        pass
    return None


class FpsProvider(Provider):
    id = "fps"
    description = "Game FPS (MangoHud CSV, gamescope frame timing, X Present) or the display refresh rate"
    poll_interval_s = 1.0
    snapshot_schema = {"fps": "num|null", "fps_source": "mangohud|gamescope_control|x_present|display|none",
                       "refresh_rate": "num", "refresh_source": "str", "game_pid": "int|null",
                       "gamescope_mode": "bool"}
    REFRESH_EVERY_S = 300
    STOP_WAIT_S = 5.0           # stop() waits this long for a poll in flight

    def __init__(self, proc: str = "/proc") -> None:
        super().__init__()
        self.proc = proc
        self._refresh: tuple[float, str] = (60.0, "default")
        self._refresh_at = 0.0
        self.debug: dict = {}
        self.present = PresentSampler()
        self.gamescope = GamescopeFrameSampler()
        self.focus_reader = read_focus_atoms
        self.runtime_dir: str | None = None          # None: $XDG_RUNTIME_DIR
        self.x11_dir = X11_DIR
        self.environ = None                          # None: os.environ (off-switch variables)
        self._session_cache: tuple[float, dict] | None = None
        self._session_gs_cache: tuple[float, dict] | None = None
        self._focus_cache: tuple[float, tuple, dict] | None = None
        self._poll_lock = threading.Lock()
        self._stopped = False

    def start(self, env) -> None:
        with self._poll_lock:
            self._stopped = False
        super().start(env)

    def stop(self) -> None:
        """Stop both samplers.  Takes the poll lock so a poll in flight cannot restart a sampler after
        this returns; a poll after stop() (an op-driven refresh) detects but starts nothing.  A poll
        stuck in a system call cannot hold shutdown: after STOP_WAIT_S the flag is set and the
        samplers are stopped without the lock (the poll checks the flag before it starts one)."""
        locked = self._poll_lock.acquire(timeout=self.STOP_WAIT_S)
        try:
            self._stopped = True
            self._stop_samplers()
        finally:
            if locked:
                self._poll_lock.release()

    def _stop_samplers(self) -> None:
        self.present.stop()
        self.gamescope.stop()

    def detect_refresh_rate(self) -> tuple[float, str]:
        r = self.env.runner
        if r.which("kscreen-doctor"):
            res = r.run(["kscreen-doctor", "-j"], timeout=5)
            if res.ok:
                try:
                    v = parse_kscreen(json.loads(res.text))
                    if v:
                        return round(v, 2), "kscreen-doctor"
                except ValueError:
                    pass
        if r.which("xrandr"):
            res = r.run(["xrandr", "--current"], timeout=5)
            v = parse_xrandr(res.text) if res.ok else None
            if v:
                return round(v, 2), "xrandr"
        return 60.0, "default"

    def _runtime_dir(self) -> str | None:
        return self.runtime_dir or os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"

    def poll(self) -> dict:
        with self._poll_lock:          # the provider thread and fps_debug may poll at the same time
            return self._poll()

    def _poll(self) -> dict:
        now = time.time()
        app = getattr(self.env, "app", None)
        config = getattr(app, "config", None) if app is not None else None
        override = float(config.get("refresh_rate_override") or 0) if config is not None else 0.0
        if override > 0:
            refresh = (override, "override")
        else:
            if now - self._refresh_at > self.REFRESH_EVERY_S:
                self._refresh = self.detect_refresh_rate()
                self._refresh_at = now
            refresh = self._refresh
        enabled, disabled = enabled_sources(config.get("fps_sources") if config is not None else None,
                                            self.environ)
        scan = procscan.scan_games(self.proc)
        game = procscan.pick_game(scan.games, self.proc)
        dbg = {"checked_at": now, "refresh": {"value": refresh[0], "source": refresh[1]},
               "never_opened": list(NEVER_OPENED)}
        if game is None:
            self._stop_samplers()
            self.debug = {**dbg, "session": {"gamescope_mode": False, "reason": "no game detected",
                                             "session_gamescope": self.session_gamescope(),
                                             "wayland_name": None, "wayland_from_pid": None},
                          "game": None, "candidates": scan.candidates, "environ_unreadable": scan.environ_unreadable,
                          "sources": {"enabled": enabled, "order": [], "chosen": "display"},
                          "chosen": "display"}
            return {"fps": refresh[0], "fps_source": "display", "refresh_rate": refresh[0],
                    "refresh_source": refresh[1], "game_pid": None, "gamescope_mode": False}

        gs, gs_reason, wl_name, wl_pid = gamescope_mode(game.pid, self.proc)
        session_gs = self.session_gamescope()
        if not gs and session_gs.get("value") and "unreadable" in gs_reason:
            gs, gs_reason, wl_name, wl_pid = gamescope_env_fallback(self._runtime_dir(), gs_reason)
        canonical = procscan.canonical_app_id(game.app_id, game.game_id)
        app_pids = set(game.app_pids or {game.pid})
        chain = procscan.ancestors(game.pid, self.proc)
        focus = self._focus(chain) if gs else {}
        tree_ids = set()
        for g in scan.games:
            if g.pid in app_pids:
                for v in (g.app_id, g.game_id, procscan.canonical_app_id(g.app_id, g.game_id)):
                    w = wire_app_id(v)
                    if w:
                        tree_ids.add(w)
        wire, mismatch = choose_wire_app_id(canonical, tree_ids, focus)
        if focus:
            focus["focused_mismatch"] = mismatch
        order = ["mangohud", "gamescope_control", "x_present"] if gs else ["mangohud", "x_present"]
        values: dict = {}

        # 1. MangoHud
        home = str(self.env.paths.home)
        if enabled["mangohud"]:
            values["mangohud"], why = mangohud_fps(mangohud_dirs(game.environ, home), game.comm, now)
        else:
            values["mangohud"], why = None, disabled["mangohud"]
        need = values["mangohud"] is None

        # 2. gamescope_control (Gaming Mode only; never on a socket file alone)
        gdbg: dict
        if not gs:
            self.gamescope.stop()
            gdbg = {"status": "not a gamescope session (Desktop Mode)"}
        elif not enabled["gamescope_control"]:
            self.gamescope.stop()
            gdbg = {"status": disabled["gamescope_control"]}
        elif not need:
            self.gamescope.stop()
            gdbg = {"status": "idle (mangohud has a value)"}
        else:
            path, sinfo = resolve_socket(game.pid, chain, self._runtime_dir(), self.proc)
            if not path and wl_pid is None and wl_name:
                path, sinfo = resolve_named_socket(wl_name, self._runtime_dir(), sinfo)
            if self._stopped:
                self._stop_samplers()
                gdbg = {"status": "provider stopped"}
            elif path and wire:
                self.gamescope.update(path, wire)
                values["gamescope_control"] = self.gamescope.fps()
                gdbg = dict(self.gamescope.stats())
            else:
                self.gamescope.stop()
                gdbg = {"socket": path, "socket_check": sinfo.get("check") if not path else "ok",
                        "status": "no usable gamescope socket" if not path else "no wire app id"}
            gdbg["resolve"] = sinfo
            gdbg["wire_app_id"] = wire

        # 3. X Present
        creds = xcred_candidates(game.pid, self._session_env(), self.proc, self._runtime_dir(), gaming=gs,
                                 x11_dir=self.x11_dir)
        if enabled["x_present"] and need and not self._stopped:
            self.present.update(app_pids, creds, app_id=canonical)
            values["x_present"] = self.present.fps()
            xstatus = self.present.status
        else:
            self.present.stop()
            xstatus = disabled.get("x_present") or "idle (mangohud has a value)"

        chosen = next((s for s in order if values.get(s) is not None), "none")
        fps = values.get(chosen)
        self.debug = {
            **dbg,
            "session": {"gamescope_mode": gs, "reason": gs_reason, "session_gamescope": session_gs,
                        "wayland_name": wl_name, "wayland_from_pid": wl_pid},
            "game": {"pid": game.pid, "comm": game.comm, "app_id": canonical, "wire_app_id": wire,
                     "id_source": game.id_source, "renderer_libs": list(game.renderer_libs),
                     "app_pids": sorted(app_pids)[:32]},
            "candidates": scan.candidates, "environ_unreadable": scan.environ_unreadable,
            "focus": focus or None,
            "sources": {"enabled": enabled, "disabled": disabled, "order": order, "chosen": chosen},
            "gamescope_control": gdbg,
            "x_present": {"status": xstatus, "attempts": list(getattr(self.present, "attempts", [])),
                          "windows": list(getattr(self.present, "watching", [])),
                          "tree_walk_used": bool(getattr(self.present, "tree_walk_used", False)),
                          "events_last_2s": self.present.events_last(2.0)
                          if hasattr(self.present, "events_last") else None},
            "x_credentials": creds,
            "mangohud": why,
            "chosen": chosen,
        }
        return {"fps": None if fps is None else round(fps), "fps_source": chosen,
                "refresh_rate": refresh[0], "refresh_source": refresh[1], "game_pid": game.pid,
                "gamescope_mode": gs}

    # ---- session helpers (cached; poll runs every second) ----------------------------------
    def _session_env(self) -> dict:
        now = time.monotonic()
        if self._session_cache and now - self._session_cache[0] < SESSION_CACHE_S:
            return self._session_cache[1]
        res = self.env.runner.run(["systemctl", "--user", "show-environment"], timeout=3)
        env = {}
        if res.ok:
            for line in res.text.splitlines():
                k, _, v = line.partition("=")
                env[k] = v
        self._session_cache = (now, env)
        return env

    def session_gamescope(self) -> dict:
        """Whether the user session is a gamescope one (debug only; never used to connect)."""
        now = time.monotonic()
        if self._session_gs_cache and now - self._session_gs_cache[0] < SESSION_CACHE_S:
            return self._session_gs_cache[1]
        desktop = self._session_env().get("XDG_CURRENT_DESKTOP", "")
        out = {"value": False, "why": f"XDG_CURRENT_DESKTOP={desktop or '(unset)'}"}
        if "gamescope" in desktop.lower():
            out = {"value": True, "why": f"XDG_CURRENT_DESKTOP={desktop}"}
        else:
            res = self.env.runner.run(["systemctl", "--user", "is-active", *SESSION_UNITS], timeout=3)
            states = res.text.split()
            active = [u for u, st in zip(SESSION_UNITS, states) if st == "active"]
            if active:
                out = {"value": True, "why": f"{active[0]} active"}
        self._session_gs_cache = (now, out)
        return out

    def _focus(self, chain: list[int]) -> dict:
        """Focused-app atoms from the Steam Xwayland root (gamescope sets them there), at most every 5 s."""
        display, auth = ":0", None
        own_ns = procscan.mnt_ns("self", self.proc)
        for pid in chain:
            if procscan.read_comm(pid, self.proc) == "steam":
                env = procscan.read_environ(pid, self.proc)
                if parse_display(env.get("DISPLAY", "")) is not None:
                    display, auth = env["DISPLAY"], env.get("XAUTHORITY")
                    if own_ns is None or procscan.mnt_ns(pid, self.proc) != own_ns:
                        # a "steam" in another mount namespace: its XAUTHORITY names a file in
                        # that namespace; read it only through its root, without following links
                        auth = (procroot.RootedPath(f"{self.proc}/{pid}/root", auth)
                                if procroot.valid_inner(auth) else None)
                break
        key = (display, auth)
        now = time.monotonic()
        if self._focus_cache and self._focus_cache[1] == key and now - self._focus_cache[0] < FOCUS_EVERY_S:
            return dict(self._focus_cache[2])
        out = {name: None for name in FOCUS_ATOMS}
        out.update(read_from_display=display, error=None)
        errors = []
        for cred in ([(display, auth), (display, None)] if auth else [(display, None)]):
            try:
                out.update(self.focus_reader(*cred))
                out["error"] = None
                break
            except (OSError, XError, ValueError, struct.error) as exc:
                errors.append(f"{cred[0]}{' (auth)' if cred[1] else ''}: {exc}")
                out["error"] = "; ".join(errors)
        self._focus_cache = (now, key, dict(out))
        return out
