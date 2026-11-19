# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""UI theme (dark / light / system) for the Chaotic E-Ink windows and pages (stdlib only).

One setting for every Chaotic app.  Where the choice is read from, first match wins:
  1. the shared Chaotic file ``$XDG_CONFIG_HOME/chaotic/theme.json`` (``{"theme": ...}``),
     which the launcher, the installer, the Pixel app and this app all read and write;
  2. ``ui.theme`` in ``chaotic.json`` (a copy kept for when the shared file is missing);
  3. ``dark``.
Setting ``ui.theme`` here (menu Settings row, ``chaotic-eink config ui.theme=light`` or the
``chaotic_set_config`` RPC) writes through to the shared file, so the change shows everywhere.
Any invalid value falls back to dark.  ``system`` follows the desktop colour scheme
(freedesktop portal, then KDE's window colour) and is dark when nothing answers.
Gaming Mode (a gamescope session: TV, controller) always uses dark.

Panel content (E-Ink 1-bit frames, Pixel LED previews) is never themed: only the
frames around it are.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Mapping, Optional

from . import paths
from .fsutil import atomic_write_json

THEMES = ("dark", "light", "system")
DEFAULT = "dark"
PORTAL_TIMEOUT_SEC = 1.5

# Tk menu palettes.  "light" is the original look, value for value (Tk's own default
# foreground is #000000).  "dark" keeps the brand orange as the selection bar, so the
# controller cursor stays the brightest thing on screen.
MENU_PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#f2f0e8", "title_fg": "#000000",
        "list_bg": "#ffffff", "list_fg": "#000000",
        "select_bg": "#1c1c1c", "select_fg": "#ffffff",
        "status_fg": "#444444", "attention_fg": "#000000",
    },
    "dark": {
        "bg": "#0f0f16", "title_fg": "#f5f5f4",
        "list_bg": "#1a1a24", "list_fg": "#f5f5f4",
        "select_bg": "#f97316", "select_fg": "#1a0d05",
        "status_fg": "#a1a1aa", "attention_fg": "#fbbf24",
    },
}


def normalize(value) -> str:
    return value if isinstance(value, str) and value in THEMES else DEFAULT


def shared_theme_file() -> Path:
    """The cross-component Chaotic theme file (kept inside the scratch prefix in dev)."""
    root = paths.home_override()
    if root is not None:
        return root / "config" / "chaotic-shared" / "theme.json"
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(base) if base else Path.home() / ".config") / "chaotic" / "theme.json"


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
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def shared_setting() -> Optional[str]:
    """The shared file's choice, or None when it is missing or invalid."""
    shared = _read_theme_file(shared_theme_file())
    value = shared.get("theme") if isinstance(shared, dict) else None
    return value if value in THEMES else None


def save_shared(name: str) -> bool:
    """Write ``name`` to the shared file atomically, keeping its other keys.  False on failure."""
    if name not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}")
    path = shared_theme_file()
    doc = _read_theme_file(path)
    doc = doc if isinstance(doc, dict) else {}
    doc["theme"] = name
    try:
        atomic_write_json(path, doc)
    except OSError:
        return False
    return True


def configured(stored: Optional[dict] = None) -> str:
    """The theme setting (dark / light / system), not yet resolved for this session."""
    shared = shared_setting()
    if shared is not None:
        return shared
    if stored is None:
        stored = _read_json(paths.chaotic_config_file())
    ui = stored.get("ui") if isinstance(stored, dict) else None
    if isinstance(ui, dict) and ui.get("theme") in THEMES:
        return ui["theme"]
    return DEFAULT


def is_gaming_mode(env: Optional[Mapping[str, str]] = None) -> bool:
    """gamescope session (Steam Gaming Mode): the menu goes fullscreen and dark."""
    env = os.environ if env is None else env
    return env.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope" or bool(env.get("GAMESCOPE_WAYLAND_DISPLAY"))


def _portal_scheme() -> Optional[str]:
    try:
        out = subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
             "--object-path", "/org/freedesktop/portal/desktop",
             "--method", "org.freedesktop.portal.Settings.ReadOne",
             "org.freedesktop.appearance", "color-scheme"],
            capture_output=True, text=True, timeout=PORTAL_TIMEOUT_SEC, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_portal_reply(out.stdout) if out.returncode == 0 else None


def parse_portal_reply(text: str) -> Optional[str]:
    """``(<uint32 1>,)`` -> dark, 2 -> light, 0 (no preference) / garbage -> None."""
    match = re.search(r"uint32\s+(\d+)", text or "")
    if not match:
        return None
    return {"1": "dark", "2": "light"}.get(match.group(1))


def parse_kdeglobals(text: str) -> Optional[str]:
    """[Colors:Window] BackgroundNormal=r,g,b -> dark when its luminance is low."""
    section = ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
        elif section == "Colors:Window" and line.startswith("BackgroundNormal="):
            try:
                r, g, b = (int(part) for part in line.split("=", 1)[1].split(",")[:3])
            except ValueError:
                return None
            return "dark" if relative_luminance(f"#{r:02x}{g:02x}{b:02x}") < 0.18 else "light"
    return None


def system_scheme() -> str:
    """The desktop's colour scheme; dark when it cannot be read."""
    found = _portal_scheme()
    if found is None:
        base = os.environ.get("XDG_CONFIG_HOME", "").strip()
        kde = (Path(base) if base else Path.home() / ".config") / "kdeglobals"
        try:
            found = parse_kdeglobals(kde.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            found = None
    return found or "dark"


def resolve(theme: Optional[str] = None, *, gaming: Optional[bool] = None) -> str:
    """dark or light for this window: Gaming Mode -> dark; system -> the desktop's scheme."""
    if gaming is None:
        gaming = is_gaming_mode()
    if gaming:
        return "dark"
    theme = normalize(configured() if theme is None else theme)
    return system_scheme() if theme == "system" else theme


def next_theme(current: str) -> str:
    current = normalize(current)
    return THEMES[(THEMES.index(current) + 1) % len(THEMES)]


# -- contrast (WCAG 2.x), used by the tests -------------------------------------------------
def relative_luminance(colour: str) -> float:
    value = colour.lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((relative_luminance(a), relative_luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)
