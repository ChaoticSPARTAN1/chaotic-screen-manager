# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Read-only /proc helpers: game process detection, environ, parent chain, tty holders."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

# comm names are lower-cased and cut at 15 characters by the kernel ("steamerrorrepor")
LAUNCHER_COMMS = {
    "steam", "steamwebhelper", "reaper", "steam-launch-wr", "pressure-vessel", "pv-bwrap", "srt-bwrap",
    "pressure-vessel-", "pv-adverb", "proton", "python3", "python", "wineserver", "wine64-preloader",
    "wine-preloader", "services.exe", "winedevice.exe", "plugplay.exe", "explorer.exe", "rpcss.exe",
    "tabtip.exe", "svchost.exe", "steam.exe", "conhost.exe", "start.exe", "sh", "bash", "gamescope",
    "gamescopereaper", "mangoapp", "steam-runtime-l", "srt-logger", "systemd",
    "crashpad_handler", "unrealcefsubpro", "steamerrorrepor",
}


def _read(path: str, mode: str = "r"):
    with open(path, mode) as f:
        return f.read()


def read_environ(pid: int, proc: str = "/proc") -> dict[str, str]:
    try:
        raw = _read(f"{proc}/{pid}/environ", "rb")
    except OSError:
        return {}
    env = {}
    for item in raw.split(b"\0"):
        if b"=" in item:
            k, v = item.split(b"=", 1)
            env[k.decode(errors="replace")] = v.decode(errors="replace")
    return env


def environ_readable(pid: int, proc: str = "/proc") -> bool:
    try:
        with open(f"{proc}/{pid}/environ", "rb") as f:
            f.read(1)
        return True
    except OSError:
        return False


def read_comm(pid: int, proc: str = "/proc") -> str:
    try:
        return _read(f"{proc}/{pid}/comm").strip()
    except OSError:
        return ""


def read_ppid(pid: int, proc: str = "/proc") -> int:
    try:
        stat = _read(f"{proc}/{pid}/stat")
        return int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def read_cmdline(pid: int, proc: str = "/proc") -> list[str]:
    try:
        return [a.decode(errors="replace") for a in _read(f"{proc}/{pid}/cmdline", "rb").split(b"\0") if a]
    except OSError:
        return []


def mnt_ns(pid, proc: str = "/proc") -> str | None:
    try:
        return os.readlink(f"{proc}/{pid}/ns/mnt")
    except OSError:
        return None


def pids(proc: str = "/proc") -> list[int]:
    try:
        return [int(d) for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return []


def ancestors(pid: int, proc: str = "/proc", limit: int = 24) -> list[int]:
    out = []
    cur = pid
    for _ in range(limit):
        cur = read_ppid(cur, proc)
        if cur <= 1:
            break
        out.append(cur)
    return out


@dataclass
class GameProcess:
    pid: int
    app_id: str
    game_id: str
    comm: str
    environ: dict
    id_source: str = "env"          # env | inherited | cgroup
    ppid: int = 0
    start: int = 0                  # /proc/<pid>/stat starttime (clock ticks since boot)
    app_pids: set = field(default_factory=set)      # every detected process of the same app (pick_game)
    renderer_libs: list = field(default_factory=list)


@dataclass
class GameScan:
    games: list
    candidates: list                # up to 12 {pid, comm, app_id, id_source, result}, for fps_debug
    environ_unreadable: int = 0


# Ids that never name a game: unset, 0, and 769 (the Steam client / Big Picture itself), as stock skips them.
NOT_A_GAME = ("", "0", "769")


def canonical_app_id(app_id: str, game_id: str) -> str:
    """Steam AppID, or for a non-Steam shortcut its 64-bit game id (low 32 bits 0x02000000); "" when
    neither names a game (0 / 769)."""
    if game_id and shortcut_id_of(game_id) is not None:
        return game_id
    if app_id not in NOT_A_GAME:
        return app_id
    return game_id if game_id not in NOT_A_GAME else ""


def shortcut_id_of(app_id: str) -> int | None:
    """Return the 32-bit shortcut id for a non-Steam game id, else None."""
    try:
        n = int(app_id)
    except (TypeError, ValueError):
        return None
    if n > 0xFFFFFFFF and (n & 0xFFFFFFFF) == 0x02000000:
        return n >> 32
    if 0x80000000 <= n <= 0xFFFFFFFF:
        return n
    return None


# The scope name steam-launch-wrapper uses (STEAM_LAUNCH_WRAPPER_SCOPE=1).  The bare
# ``app-steam-<n>.scope`` form is not accepted: KDE/systemd name the scope of a launcher-started
# app ``app-<desktop-id>-<random>.scope``, so Steam started from the KDE menu lands in
# ``app-steam-<random>.scope`` and every long-lived Steam helper would look like a game.
CGROUP_SCOPE = re.compile(r"/app-steam-app(\d+)-\d+\.scope$", re.M)


def _has_ids(app: str, game: str) -> bool:
    return not (app in NOT_A_GAME and game in NOT_A_GAME)


def _infra(comm: str) -> str | None:
    c = comm.lower()
    if c in LAUNCHER_COMMS:
        return "launcher/infrastructure"
    if c.startswith(("steam", "pressure", "pv-", "srt-")):
        return "steam runtime prefix"
    return None


_CGROUP_CACHE: dict = {}


def cgroup_app_id(pid: int, proc: str = "/proc", start: int = 0, now: float | None = None) -> str:
    """The Steam app id in the process's systemd scope name, or '' (cached 10 s per pid + start)."""
    now = time.monotonic() if now is None else now
    key = (proc, pid, start)
    hit = _CGROUP_CACHE.get(key)
    if hit and now - hit[0] < 10.0:
        return hit[1]
    try:
        text = _read(f"{proc}/{pid}/cgroup")
    except OSError:
        text = ""
    m = CGROUP_SCOPE.search(text)
    value = m.group(1) if m and m.group(1) != "0" else ""
    if len(_CGROUP_CACHE) > 4096:
        _CGROUP_CACHE.clear()
    _CGROUP_CACHE[key] = (now, value)
    return value


def _dir_uid(path: str) -> int | None:
    try:
        return os.stat(path).st_uid
    except OSError:
        return None


def _real_uid(pid: int, proc: str) -> int | None:
    try:
        for line in _read(f"{proc}/{pid}/status").splitlines():
            if line.startswith("Uid:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def owned_by_us(pid: int, proc: str = "/proc", uid: int | None = None) -> bool:
    """True for processes running as us.  A non-dumpable process (one that exec'd a binary with file
    capabilities, for example) has a root-owned /proc/<pid>; its real uid in ``status`` still says
    whose it is (its environ is then unreadable and the app id comes from an ancestor or the cgroup)."""
    uid = os.getuid() if uid is None else uid
    owner = _dir_uid(f"{proc}/{pid}")
    if owner == uid:
        return True
    if owner != 0 or pid == 2 or read_ppid(pid, proc) == 2:     # other users; kernel threads
        return False
    return _real_uid(pid, proc) == uid


def _stat_fields(pid: int, proc: str) -> tuple[int, int]:
    """(ppid, starttime) from /proc/<pid>/stat; zeros when unreadable or short."""
    try:
        fields = _read(f"{proc}/{pid}/stat").rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return 0, 0
    out = []
    for i in (1, 19):
        try:
            out.append(int(fields[i]))
        except (ValueError, IndexError):
            out.append(0)
    return out[0], out[1]


def scan_games(proc: str = "/proc") -> GameScan:
    """Processes of ours that belong to a Steam app and are not launcher/infrastructure.

    The app id comes from the process's own SteamAppId/SteamGameId (``env``), else from the
    nearest ancestor that has one (``inherited``: reaper and steam-launch-wrapper carry it even when
    the game's environment is unreadable or rewritten), else from the
    ``app-steam-app<id>-<n>.scope`` cgroup steam-launch-wrapper creates (``cgroup``).  The launcher filter runs after the id is
    known, so launchers still drop out."""
    uid = os.getuid()
    recs: dict[int, dict] = {}
    unreadable = 0
    for pid in pids(proc):
        if not owned_by_us(pid, proc, uid):
            continue
        env: dict = {}
        try:
            raw = _read(f"{proc}/{pid}/environ", "rb")
            for item in raw.split(b"\0"):
                if b"=" in item:
                    k, v = item.split(b"=", 1)
                    env[k.decode(errors="replace")] = v.decode(errors="replace")
        except OSError:
            unreadable += 1
        ppid, start = _stat_fields(pid, proc)
        recs[pid] = {"env": env, "ppid": ppid, "start": start,
                     "app": env.get("SteamAppId") or "", "game": env.get("SteamGameId") or ""}
    games: list[GameProcess] = []
    cands: list[dict] = []
    for pid, r in recs.items():
        app, game, source = r["app"], r["game"], "env"
        if not _has_ids(app, game):
            source = ""
            cur, seen = r["ppid"], {pid}
            for _ in range(24):
                parent = recs.get(cur)
                if parent is None or cur in seen:
                    break
                seen.add(cur)
                if _has_ids(parent["app"], parent["game"]):
                    app, game, source = parent["app"], parent["game"], "inherited"
                    break
                cur = parent["ppid"]
        comm = read_comm(pid, proc)
        why = _infra(comm)
        if not source and why is None:         # infrastructure would be dropped anyway: skip the read
            cg = cgroup_app_id(pid, proc, r["start"])
            if cg:
                app, game, source = cg, "", "cgroup"
        if not source:
            continue
        cands.append({"pid": pid, "comm": comm, "app_id": canonical_app_id(app, game), "id_source": source,
                      "result": "kept" if why is None else f"filtered:{why}"})
        if why is None:
            games.append(GameProcess(pid, app, game, comm, r["env"], source, r["ppid"], r["start"]))
    cands.sort(key=lambda c: (c["result"] != "kept", c["pid"]))
    return GameScan(games, cands[:12], unreadable)


def find_games(proc: str = "/proc") -> list[GameProcess]:
    """Processes belonging to a Steam app that are not launcher/infrastructure (see scan_games)."""
    return scan_games(proc).games


RENDERER_LIBS = ("libvulkan", "winevulkan", "libGL", "libEGL")
OVERLAY_LIB = "gameoverlayrenderer"
_MAPS_CACHE: dict = {}


def renderer_libs(pid: int, start: int = 0, proc: str = "/proc", now: float | None = None) -> list[str]:
    """Graphics libraries ``pid`` has mapped, plus ``gameoverlayrenderer`` when Steam's overlay is
    mapped (cached 10 s per pid and start time)."""
    now = time.monotonic() if now is None else now
    key = (proc, pid, start)
    hit = _MAPS_CACHE.get(key)
    if hit and now - hit[0] < 10.0:
        return hit[1]
    wanted = RENDERER_LIBS + (OVERLAY_LIB,)
    found: set[str] = set()
    try:
        with open(f"{proc}/{pid}/maps", errors="replace") as f:
            for line in f:
                for lib in wanted:
                    if lib in line:
                        found.add(lib)
                if len(found) == len(wanted):
                    break
    except OSError:
        pass
    libs = sorted(found)
    if len(_MAPS_CACHE) > 256:
        _MAPS_CACHE.clear()
    _MAPS_CACHE[key] = (now, libs)
    return libs


def renderer_rank(libs: list[str]) -> int:
    """2: Vulkan mapped; 1: GL/EGL mapped and not explained by Steam's overlay (which is preloaded
    into every process of a Steam game and pulls in libGL); 0: no renderer evidence."""
    if "libvulkan" in libs or "winevulkan" in libs:
        return 2
    if ("libGL" in libs or "libEGL" in libs) and OVERLAY_LIB not in libs:
        return 1
    return 0


def pick_game(games: list[GameProcess], proc: str = "/proc") -> GameProcess | None:
    """The game's main process: among the processes of the most common app id, the best renderer
    (Vulkan over GL/EGL; GL that only Steam's overlay brings in does not count), newest first on a
    tie, else the newest process.  ``app_pids`` on the result lists every detected process of that app."""
    if not games:
        return None
    by_app: dict[str, list[GameProcess]] = {}
    for g in games:
        by_app.setdefault(canonical_app_id(g.app_id, g.game_id), []).append(g)
    best = max(by_app.values(), key=len)
    for g in best:
        g.renderer_libs = renderer_libs(g.pid, g.start, proc)
    chosen = max(best, key=lambda g: (renderer_rank(g.renderer_libs), g.start, g.pid))
    chosen.app_pids = {g.pid for g in best}
    return chosen


PF_KTHREAD = 0x00200000


def is_kernel_thread(pid: int, proc: str = "/proc") -> bool:
    """Kernel threads (PF_KTHREAD in /proc/<pid>/stat flags) have no file table, so they never hold a tty."""
    try:
        stat = Path(f"{proc}/{pid}/stat").read_text()
        fields = stat[stat.rindex(")") + 2:].split()
        return bool(int(fields[6]) & PF_KTHREAD)   # field 9 overall = 7th after "(comm)"
    except (OSError, ValueError, IndexError):
        return False


def summarize_unknown(unknown: list, examples: int = 5) -> dict:
    """Compact form of the unknown-holder list for status responses (the full list stays in doctor/debug)."""
    return {"count": len(unknown), "examples": unknown[:examples]}


def tty_holders(tty: str, proc: str = "/proc", own_pid: int | None = None) -> dict:
    """Scan /proc/*/fd for links to ``tty``. Unreadable fd dirs of user-space processes are
    'unknown holders' (kernel threads are skipped: they cannot hold a file descriptor)."""
    real = os.path.realpath(tty)
    holders, unknown = [], []
    me = os.getpid() if own_pid is None else own_pid
    for pid in pids(proc):
        if pid == me:
            continue
        fd_dir = f"{proc}/{pid}/fd"
        try:
            fds = os.listdir(fd_dir)
        except PermissionError:
            if is_kernel_thread(pid, proc):
                continue
            try:
                uid = os.stat(f"{proc}/{pid}").st_uid
            except OSError:
                uid = None
            unknown.append({"pid": pid, "uid": uid, "comm": read_comm(pid, proc)})
            continue
        except OSError:
            continue
        for fd in fds:
            try:
                if os.path.realpath(f"{fd_dir}/{fd}") == real:
                    holders.append({"pid": pid, "comm": read_comm(pid, proc)})
                    break
            except OSError:
                continue
    return {"holders": holders, "unknown": unknown}


def process_running(names, proc: str = "/proc") -> list[int]:
    names = tuple(names)
    return [pid for pid in pids(proc) if read_comm(pid, proc).startswith(names)]
