# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Every path, port and name Chaotic E-Ink uses, in one place.

Stdlib only.  ``CHAOTIC_EINK_HOME`` relocates every per-user location under a single
prefix (``$CHAOTIC_EINK_HOME/{share,config,state,bin,systemd,applications,icons}``) so
scratch installs and the test-suite never touch the real home directory.

All values are computed by functions (not import-time constants) where they depend on
the environment, so tests can change the environment and get consistent answers.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "chaotic-eink"
SERVICE = "chaotic-eink-daemon"
SERVICE_UNIT = f"{SERVICE}.service"
MAINT_SERVICE_UNIT = "chaotic-eink-maint.service"
MAINT_TIMER_UNIT = "chaotic-eink-maint.timer"
MCP_SERVER_NAME = "chaotic-eink"

HOST = "127.0.0.1"
PORT = 39162
DRY_RUN_PORT = 39163
REMOTE_PORT = 39164  # reserved for the later phone remote; never bound today

# Stock JSAUX app (read-only from our side, except the LIVE-phase handoff).
STOCK_SERVICE_UNIT = "jsaux-eink-daemon.service"
STOCK_PORT = 39062
STOCK_DROPIN_NAME = "50-chaotic-handoff.conf"
SHARED_BLE_ADAPTER_LOCK = Path("/tmp/jsaux-ble-adapter.lock")
SHARED_BLE_FOREGROUND_PRIORITY = Path("/tmp/jsaux-ble-foreground-priority.json")

# The Pixel side owns Codex adoption.  We only ever *print* this command.
PIXEL_ADOPT_CODEX_CMD = "chaotic-pixel adopt-codex"
JSAUX_PIXEL_RUNTIME = Path.home() / ".local/lib/jsaux-matrixlink"

# Upstream tracking (maintainers only; missing -> "unavailable").  Nothing is hard-coded: the repo
# is the checkout install.sh ran from (recorded in INSTALL.json) or $CHAOTIC_EINK_REPO, and the
# maintainer root (updater script + JSAUX source mirror) is $CHAOTIC_EINK_DEV_ROOT, or two levels
# above the repo when that folder really holds update-jsaux-sources.sh and an E-Ink/ mirror and
# both belong to this user (see trusted_dev_root).
_DEV_NAMES = ("REPO", "DECKY_ROOT", "UPDATER", "MIRROR")


def _installed_repo() -> Path:
    env = os.environ.get("CHAOTIC_EINK_REPO", "").strip()
    if env:
        return Path(env)
    try:
        import json
        rec = json.loads((app_dir() / "INSTALL.json").read_text())
        if rec.get("repo"):
            return Path(rec["repo"])
    except (OSError, ValueError):
        pass
    return Path(__file__).resolve().parent.parent


def _owned_and_private(st: os.stat_result) -> bool:
    """Owned by the current user and not writable by group or others."""
    return st.st_uid == os.getuid() and not (st.st_mode & 0o022)


def trusted_dev_root(guess: Path) -> bool:
    """True when ``guess`` looks like the maintainer's own decky root and nobody else can plant code in it.

    The guess is only a convenience for the maintainer layout; a clone unpacked into /tmp or
    ~/Downloads must never make ``upstream check`` run a script someone else put next to it.  So the
    folder and update-jsaux-sources.sh must both belong to this uid, must not be group/other
    writable, the script must be a real executable file (not a symlink), and E-Ink/ must be a folder.
    """
    import stat
    try:
        root_st = os.stat(guess)
        script_st = os.lstat(guess / "update-jsaux-sources.sh")
        mirror_st = os.lstat(guess / "E-Ink")
    except OSError:
        return False
    return (stat.S_ISDIR(root_st.st_mode) and _owned_and_private(root_st)
            and stat.S_ISREG(script_st.st_mode) and _owned_and_private(script_st)
            and bool(script_st.st_mode & 0o100)
            and stat.S_ISDIR(mirror_st.st_mode) and mirror_st.st_uid == os.getuid())


def _dev_root() -> Path | None:
    env = os.environ.get("CHAOTIC_EINK_DEV_ROOT", "").strip()
    if env:
        return Path(env)  # an explicit choice always wins
    guess = _installed_repo().parent.parent
    return guess if trusted_dev_root(guess) else None


def __getattr__(name: str):
    if name == "REPO":
        return _installed_repo()
    if name in ("DECKY_ROOT", "UPDATER", "MIRROR"):
        root = _dev_root() or Path("/nonexistent/chaotic-eink-dev-root")
        return {"DECKY_ROOT": root, "UPDATER": root / "update-jsaux-sources.sh", "MIRROR": root / "E-Ink"}[name]
    raise AttributeError(name)

ROLES = ("daemon", "cli", "mcp", "app", "menu")
WRAPPER_ROLES = {
    "chaotic-eink": "cli",
    "chaotic-eink-daemon": "daemon",
    "chaotic-eink-mcp": "mcp",
    "chaotic-eink-app": "app",
}


def home_override() -> Path | None:
    value = os.environ.get("CHAOTIC_EINK_HOME", "").strip()
    return Path(value).expanduser().resolve() if value else None


def _user_dir(env: str, default: str) -> Path:
    value = os.environ.get(env, "").strip()
    return Path(value) if value else Path.home() / default


def share_dir() -> Path:
    root = home_override()
    return root / "share" if root else _user_dir("XDG_DATA_HOME", ".local/share") / APP_NAME


def pictures_dir() -> Path:
    """The user's Pictures folder (XDG user-dirs), under /home so SteamOS updates never touch it."""
    root = home_override()
    if root:
        return root / "Pictures"
    try:
        for line in (Path.home() / ".config/user-dirs.dirs").read_text().splitlines():
            if line.startswith("XDG_PICTURES_DIR="):
                value = line.split("=", 1)[1].strip().strip('"').replace("$HOME", str(Path.home()))
                if value and value != str(Path.home()):
                    return Path(value)
    except OSError:
        pass
    return Path.home() / "Pictures"


def albums_dir() -> Path:
    """Photo albums: ~/Pictures/Chaotic Albums (one folder per album, originals untouched)."""
    value = os.environ.get("CHAOTIC_ALBUMS_DIR", "").strip()
    return Path(value).expanduser() if value else pictures_dir() / "Chaotic Albums"


def config_dir() -> Path:
    root = home_override()
    return root / "config" if root else _user_dir("XDG_CONFIG_HOME", ".config") / APP_NAME


def state_dir() -> Path:
    root = home_override()
    return root / "state" if root else _user_dir("XDG_STATE_HOME", ".local/state") / APP_NAME


def bin_dir() -> Path:
    root = home_override()
    return root / "bin" if root else Path.home() / ".local/bin"


def systemd_user_dir() -> Path:
    root = home_override()
    return root / "systemd" if root else _user_dir("XDG_CONFIG_HOME", ".config") / "systemd/user"


def applications_dir() -> Path:
    root = home_override()
    return root / "applications" if root else _user_dir("XDG_DATA_HOME", ".local/share") / "applications"


def icons_dir() -> Path:
    root = home_override()
    return root / "icons" if root else _user_dir("XDG_DATA_HOME", ".local/share") / "icons/hicolor"


def desktop_dir() -> Path:
    root = home_override()
    return root / "Desktop" if root else Path.home() / "Desktop"


# -- installed application tree ----------------------------------------------------

def app_dir() -> Path:
    return share_dir() / "app"


def upstream_dir() -> Path:
    return app_dir() / "upstream"


def fonts_dir() -> Path:
    return app_dir() / "fonts"


def templates_dir() -> Path:
    return app_dir() / "templates"


def wheelhouse_dir() -> Path:
    return share_dir() / "wheelhouse"


def pure_dir() -> Path:
    return share_dir() / "pure"


def runtime_dir() -> Path:
    return share_dir() / "runtime"


def private_python_dir() -> Path:
    return share_dir() / "python"


def lock_file() -> Path:
    return share_dir() / "wheels.lock.json"


def python_runtime_lock() -> Path:
    return share_dir() / "python-runtime.lock"


def pristine_zip() -> Path:
    return app_dir() / "pristine.zip"


def pristine_manifest() -> Path:
    return app_dir() / "pristine.sha256"


# -- config / state ---------------------------------------------------------------

def chaotic_config_file() -> Path:
    return config_dir() / "chaotic.json"


def owner_flag() -> Path:
    return config_dir() / "OWNER_CHAOTIC"


def health_file() -> Path:
    return state_dir() / "health.json"


def last_frame_png() -> Path:
    return state_dir() / "last_frame.png"


def last_frame_meta() -> Path:
    return state_dir() / "last_frame.json"


def jobs_dir() -> Path:
    return state_dir() / "jobs"


def heal_log() -> Path:
    return state_dir() / "heal.log"


def os_stamp() -> Path:
    return state_dir() / "os-stamp"


def runtime_build_lock() -> Path:
    return state_dir() / "runtime.lock"


def upstream_state() -> Path:
    return state_dir() / "upstream.json"


def next_abi_report() -> Path:
    return state_dir() / "next-abi.json"


def stock_settings_dir() -> Path:
    root = home_override()
    if root:
        return root / "homebrew/settings/jsaux-eink-display"
    return Path.home() / "homebrew/settings/jsaux-eink-display"


def wrapper_path(name: str = "chaotic-eink") -> Path:
    return bin_dir() / name


def runtime_user_dir() -> Path:
    value = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    return Path(value) if value else Path(f"/run/user/{os.getuid()}")


def desktop_lease() -> Path:
    return runtime_user_dir() / "chaotic-eink-desktop.lock"


def is_dry_run_env() -> bool:
    return os.environ.get("CHAOTIC_EINK_DRY_RUN", "").strip() == "1"


def daemon_port() -> int:
    value = os.environ.get("CHAOTIC_EINK_PORT", "").strip()
    if value:
        return int(value)
    return DRY_RUN_PORT if is_dry_run_env() else PORT


def daemon_url() -> str:
    value = os.environ.get("CHAOTIC_EINK_URL", "").strip()
    return value.rstrip("/") if value else f"http://{HOST}:{daemon_port()}"


def repair_session_env(env: dict | None = None) -> dict:
    """Set XDG_RUNTIME_DIR / DBUS_SESSION_BUS_ADDRESS when missing (Codex strips them)."""
    target = os.environ if env is None else env
    runtime = f"/run/user/{os.getuid()}"
    target.setdefault("XDG_RUNTIME_DIR", runtime)
    if not target.get("DBUS_SESSION_BUS_ADDRESS"):
        target["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={target['XDG_RUNTIME_DIR']}/bus"
    return target
