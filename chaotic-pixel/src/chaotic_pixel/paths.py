# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Every file location, resolved from the environment once per process.

Production: XDG locations under ``$HOME``.
Dev / test instance: ``CHAOTIC_PIXEL_HOME`` set -> config, state, data, cache and
runtime all live below it, the HTTP port defaults to 39157, and real tty paths
are refused unconditionally (see core/hw.py).

Shared global files (Claude, Codex, Steam) are resolved from ``CLAUDE_CONFIG_DIR``,
``CODEX_HOME``, ``HOME`` and an explicit ``steam_root`` so tests can point them at
scratch copies.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP = "chaotic-pixel"
PROD_PORT = 39152
DEV_PORT = 39157
STOCK_UNIT = "jsaux-matrix-hub.service"
OUR_UNIT = "chaotic-pixel.service"


def _env_path(name: str) -> Path | None:
    v = os.environ.get(name)
    return Path(v) if v else None


@dataclass(frozen=True)
class Paths:
    home: Path
    dev_root: Path | None
    config_dir: Path
    state_dir: Path
    data_dir: Path
    cache_dir: Path
    runtime_dir: Path
    bin_dir: Path
    systemd_user_dir: Path
    port: int

    # ---- construction -------------------------------------------------------------
    @classmethod
    def from_env(cls) -> "Paths":
        home = Path(os.environ.get("HOME") or os.path.expanduser("~"))
        dev = _env_path("CHAOTIC_PIXEL_HOME")
        port = int(os.environ.get("CHAOTIC_PIXEL_PORT") or (DEV_PORT if dev else PROD_PORT))
        if dev:
            return cls(home, dev, dev / "config", dev / "state", dev / "data", dev / "cache",
                       dev / "runtime", dev / "bin", dev / "systemd", port)
        xdg_config = _env_path("XDG_CONFIG_HOME") or home / ".config"
        xdg_state = _env_path("XDG_STATE_HOME") or home / ".local/state"
        xdg_data = _env_path("XDG_DATA_HOME") or home / ".local/share"
        xdg_cache = _env_path("XDG_CACHE_HOME") or home / ".cache"
        runtime = _env_path("XDG_RUNTIME_DIR")
        rt = (runtime / APP) if runtime else (xdg_cache / APP / "run")
        return cls(home, None, xdg_config / APP, xdg_state / APP, xdg_data / APP, xdg_cache / APP, rt,
                   home / ".local/bin", xdg_config / "systemd/user", port)

    @property
    def dev(self) -> bool:
        return self.dev_root is not None

    # ---- our files ------------------------------------------------------------------
    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.json"

    @property
    def shared_theme_file(self) -> Path:
        """The look every Chaotic app shares: $XDG_CONFIG_HOME/chaotic/theme.json (inside the dev root in dev)."""
        if self.dev_root is not None:
            return self.dev_root / "config" / "chaotic-shared" / "theme.json"
        return self.config_dir.parent / "chaotic" / "theme.json"

    @property
    def owner_file(self) -> Path:
        return self.state_dir / "owner.json"

    @property
    def marker_file(self) -> Path:
        return self.state_dir / "takeover.marker"

    @property
    def handback_pending(self) -> Path:
        return self.state_dir / "handback.pending"

    @property
    def log_file(self) -> Path:
        return self.state_dir / "chaotic-pixel.log"

    @property
    def assets_dir(self) -> Path:
        return self.data_dir / "assets"

    @property
    def upload_dir(self) -> Path:
        return self.cache_dir / "upload"

    @property
    def user_screens_dir(self) -> Path:
        return self.config_dir / "screens"

    @property
    def user_providers_dir(self) -> Path:
        return self.config_dir / "providers"

    @property
    def launcher(self) -> Path:
        return self.bin_dir / APP

    @property
    def app_dir(self) -> Path:
        return self.data_dir / "app"

    @property
    def vendor_dir(self) -> Path:
        return self.data_dir / "vendor"

    @property
    def import_dir(self) -> Path:
        return self.data_dir / "import"

    @property
    def doctor_file(self) -> Path:
        return self.state_dir / "doctor.json"

    @property
    def device_id_file(self) -> Path:
        return self.state_dir / "device-id"

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    # ---- shared global files (never written by the daemon; see integrations/) ------
    @property
    def claude_config_dir(self) -> Path | None:
        return _env_path("CLAUDE_CONFIG_DIR")

    @property
    def claude_json(self) -> Path:
        d = self.claude_config_dir
        return (d / ".claude.json") if d else self.home / ".claude.json"

    @property
    def claude_settings(self) -> Path:
        d = self.claude_config_dir
        return (d / "settings.json") if d else self.home / ".claude/settings.json"

    @property
    def codex_home(self) -> Path:
        return _env_path("CODEX_HOME") or self.home / ".codex"

    @property
    def codex_config(self) -> Path:
        return self.codex_home / "config.toml"

    @property
    def codex_hooks(self) -> Path:
        return self.codex_home / "hooks.json"

    def steam_root(self, override: str | None = None) -> Path:
        if override:
            return Path(override)
        return self.home / ".local/share/Steam"

    # ---- stock JSAUX files (read-only) ----------------------------------------------
    @property
    def stock_runtime(self) -> Path:
        return self.home / ".local/lib/jsaux-matrixlink"

    @property
    def stock_daemon(self) -> Path:
        return self.home / ".local/bin/jsaux-matrix-daemon"

    @property
    def stock_unit_file(self) -> Path:
        return self.home / ".config/systemd/user" / STOCK_UNIT

    @property
    def stock_release_json(self) -> Path:
        return self.stock_runtime / "refresh/release.json"

    def ensure(self) -> "Paths":
        for d in (self.config_dir, self.state_dir, self.data_dir, self.cache_dir, self.runtime_dir,
                  self.assets_dir, self.upload_dir):
            d.mkdir(parents=True, exist_ok=True)
        return self


def current() -> Paths:
    return Paths.from_env()
