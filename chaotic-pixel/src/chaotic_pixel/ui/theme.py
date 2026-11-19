# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Which look (dark or light) the app window and web UI use. Stdlib only.

One setting for every Chaotic app: the shared file ``$XDG_CONFIG_HOME/chaotic/theme.json``
(``{"theme": "dark" | "light" | "system"}``, see ``Paths.shared_theme_file``), which the launcher, the
installer and the E-Ink app read and write too.  ``settings.ui_theme`` in the daemon config is this
app's copy, used while the shared file is missing; changing it (Settings → Look, ``update_settings``)
writes through to the shared file.  ``dark`` is the default.
``system`` asks the freedesktop portal (org.freedesktop.appearance color-scheme), then falls back to
the KDE window background in kdeglobals, else dark. Gaming Mode (a gamescope session) always uses dark;
Steam's own variables are not a sign of it, since Steam also runs on the desktop.
Anything unreadable or invalid resolves to dark. The colours themselves live in web/style.css;
WINDOW_COLOR is only the window background shown before the page paints and must match --bg there.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from ..core.fsutil import atomic_write
from ..core.spawn import Runner

THEMES = ("dark", "light", "system")
DEFAULT = "dark"
WINDOW_COLOR = {"dark": "#0b0b10", "light": "#f4f4f8"}
PORTAL_CMD = ["gdbus", "call", "--session", "--timeout", "1", "--dest", "org.freedesktop.portal.Desktop",
              "--object-path", "/org/freedesktop/portal/desktop", "--method",
              "org.freedesktop.portal.Settings.ReadOne", "org.freedesktop.appearance", "color-scheme"]


def normalize(value) -> str:
    return value if isinstance(value, str) and value in THEMES else DEFAULT


THEME_FILE_MAX = 4096          # the shared theme file is a few bytes of JSON


def _read_theme_file(path):
    """The shared theme file as JSON, or None.  Every Chaotic app reads it, often on a UI or event
    thread, so it is opened non-blocking without following a symlink, must be a regular file and is
    read only up to THEME_FILE_MAX bytes (a FIFO, a device or a huge file reads as missing)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    except (OSError, TypeError, ValueError):
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > THEME_FILE_MAX:
            return None
        chunks, left = [], THEME_FILE_MAX + 1
        while left > 0:
            chunk = os.read(fd, left)
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > THEME_FILE_MAX:
            return None
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)


def _read_json(path: Path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def read_shared(shared_file: Path | None) -> str | None:
    """The shared file's choice, or None when it is missing or invalid."""
    data = _read_theme_file(shared_file) if shared_file is not None else None
    value = data.get("theme") if isinstance(data, dict) else None
    return value if value in THEMES else None


def save_shared(value: str, shared_file: Path) -> bool:
    """Write ``value`` to the shared file atomically, keeping its other keys.  False when it can't."""
    if value not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}")
    data = _read_theme_file(shared_file)
    data = data if isinstance(data, dict) else {}
    data["theme"] = value
    try:
        atomic_write(Path(shared_file), json.dumps(data, indent=2) + "\n")
    except OSError:
        return False
    return True


def read_setting(config_file: Path, shared_file: Path | None = None) -> str:
    """The shared file's choice, else settings.ui_theme from the daemon's config.json, else dark."""
    shared = read_shared(shared_file)
    if shared is not None:
        return shared
    data = _read_json(config_file)
    settings = data.get("settings") if isinstance(data, dict) else None
    return normalize(settings.get("ui_theme") if isinstance(settings, dict) else None)


def gaming_mode(env=None) -> bool:
    """True in a gamescope session (SteamOS Gaming Mode)."""
    env = os.environ if env is None else env
    return env.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope" or bool(env.get("GAMESCOPE_WAYLAND_DISPLAY"))


def _portal(runner) -> str | None:
    try:
        r = runner.run(PORTAL_CMD, timeout=2)
    except OSError:
        return None
    if not r.ok:
        return None
    m = re.search(r"uint32\s+(\d+)", r.text)
    if not m:
        return None
    return {"1": "dark", "2": "light"}.get(m.group(1))   # 0 = no preference


def _luminance(rgb) -> float:
    c = [v / 255 for v in rgb]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _kdeglobals(path: Path) -> str | None:
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return None
    section = re.search(r"^\[Colors:Window\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    if not section:
        return None
    m = re.search(r"^BackgroundNormal\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", section.group(1), re.M)
    if not m:
        return None
    return "light" if _luminance([min(255, int(v)) for v in m.groups()]) > 0.4 else "dark"


def system_scheme(env=None, runner=None) -> str:
    env = os.environ if env is None else env
    found = _portal(runner or Runner())
    if found is None:
        cfg = Path(env.get("XDG_CONFIG_HOME") or Path(env.get("HOME", "~")).expanduser() / ".config")
        found = _kdeglobals(cfg / "kdeglobals")
    return found or DEFAULT


def resolve(setting, env=None, runner=None) -> str:
    """The concrete look, ``dark`` or ``light``."""
    env = os.environ if env is None else env
    if gaming_mode(env):
        return "dark"
    setting = normalize(setting)
    if setting == "system":
        return system_scheme(env, runner)
    return setting
