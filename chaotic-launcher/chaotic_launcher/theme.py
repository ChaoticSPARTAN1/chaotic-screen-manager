# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Light / dark look for the launcher: the two palettes, the persisted choice and how it resolves.

The choice is one word, ``dark`` (the default), ``light`` or ``system``, kept in the file every
Chaotic app shares, ``$XDG_CONFIG_HOME/chaotic/theme.json`` (``{"theme": "dark"}``), so one setting
applies everywhere.  ``system`` follows the desktop: the freedesktop portal's ``color-scheme``
first, then the KDE colour scheme in ``kdeglobals``; anything unknown means dark.  Gaming Mode
(a gamescope session: a TV and a controller) always uses dark.  Steam's own variables
(SteamAppId, SteamGameId) are not a sign of Gaming Mode: Steam also runs on the desktop.

Only the launcher's own chrome is themed.  What a panel shows (the preview images and each
tile's ``screen_bg``) is never recoloured: previews sit in a neutral frame in both looks.

Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

CHOICES = ("dark", "light", "system")
DEFAULT = "dark"

# Every colour the hub draws with.  Text pairs meet WCAG AA (4.5:1 body text, 3:1 large text and
# UI outlines such as the focus ring); tests/test_launcher.py checks the main pairs.
PALETTES: dict[str, dict] = {
    "dark": {
        "bg": "#0f0f16",          # window
        "tile": "#1a1a24",        # tile face
        "tile_edge": "#2c2c3a",   # unfocused tile outline (decorative)
        "focus": "#f97316",       # focus ring, "Open" hint, flash messages
        "text": "#f5f5f4",        # wordmark, tile titles
        "muted": "#a1a1aa",       # subtitle, status lines, footer hints
        "faint": "#8b8b95",       # credit + version (must stay readable: GPL 7(b) credit)
        "frame": "#3a3a48",       # neutral frame around a panel preview
        "level": {"ok": "#22c55e", "warn": "#f59e0b", "off": "#71717a"},
        "chaos": ("#fb923c", "#ef4444", "#c026d3"),
    },
    "light": {
        "bg": "#f4f3f0",
        "tile": "#ffffff",
        "tile_edge": "#d6d5d0",
        "focus": "#c2410c",       # the brand orange, deep enough to read on white
        "text": "#18181b",
        "muted": "#52525b",
        "faint": "#5f5f69",
        "frame": "#3f3f46",       # a dark bezel, so paper-white and black panels both stand out
        "level": {"ok": "#15803d", "warn": "#b45309", "off": "#71717a"},
        "chaos": ("#ea580c", "#dc2626", "#a21caf"),
    },
}


def config_file(home: Path | None = None, environ: dict | None = None) -> Path:
    env = os.environ if environ is None else environ
    home = Path(home if home is not None else env.get("HOME") or Path.home())
    return Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "chaotic" / "theme.json"


def normalise(value) -> str | None:
    value = str(value).strip().lower() if isinstance(value, str) else None
    return value if value in CHOICES else None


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


def load_choice(home: Path | None = None, environ: dict | None = None) -> str:
    """The saved choice; ``dark`` when there is none or it is not one of CHOICES."""
    data = _read_theme_file(config_file(home, environ))
    return normalise(data.get("theme") if isinstance(data, dict) else None) or DEFAULT


def save_choice(choice: str, home: Path | None = None, environ: dict | None = None) -> bool:
    """Writes the choice atomically, keeping any other keys in the shared file."""
    choice = normalise(choice)
    if choice is None:
        raise ValueError(f"theme must be one of {', '.join(CHOICES)}")
    path = config_file(home, environ)
    data = _read_theme_file(path)
    data = data if isinstance(data, dict) else {}
    data["theme"] = choice
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    except OSError:
        return False
    try:
        with os.fdopen(fd, "w") as fh:
            os.fchmod(fh.fileno(), 0o644)          # a normal config file (mkstemp makes 0600)
            fh.write(json.dumps(data, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
    return True


def next_choice(choice: str) -> str:
    choice = normalise(choice) or DEFAULT
    return CHOICES[(CHOICES.index(choice) + 1) % len(CHOICES)]


def gaming_mode(environ: dict | None = None) -> bool:
    """A gamescope session (the TV + controller session), always dark."""
    env = os.environ if environ is None else environ
    return env.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope" or bool(env.get("GAMESCOPE_WAYLAND_DISPLAY"))


# -- "system" ---------------------------------------------------------------------------------------

def portal_scheme(run=subprocess.run, timeout: float = 1.0) -> str | None:
    """'dark' / 'light' from the freedesktop portal's color-scheme, None for no preference/failure."""
    try:
        out = run(["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
                   "--object-path", "/org/freedesktop/portal/desktop",
                   "--method", "org.freedesktop.portal.Settings.ReadOne",
                   "org.freedesktop.appearance", "color-scheme"],
                  capture_output=True, text=True, timeout=timeout, check=False).stdout
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    match = re.search(r"uint32\s+(\d+)", out or "")
    return {"1": "dark", "2": "light"}.get(match.group(1)) if match else None


def kde_scheme(text: str) -> str | None:
    """'dark' / 'light' from kdeglobals: the scheme's name if it says so, else the luminance of
    [Colors:Window] BackgroundNormal."""
    section, name, window_bg = "", "", None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line
            continue
        key, _, value = line.partition("=")
        if section == "[General]" and key.strip() == "ColorScheme":
            name = value.strip().lower()
        elif section == "[Colors:Window]" and key.strip() == "BackgroundNormal":
            try:
                rgb = [int(p) for p in value.split(",")[:3]]
                if len(rgb) == 3:
                    window_bg = rgb
            except ValueError:
                pass
    if "dark" in name:
        return "dark"
    if window_bg is not None:
        return "dark" if luminance("#%02x%02x%02x" % tuple(max(0, min(255, c)) for c in window_bg)) < 0.4 else "light"
    if "light" in name:
        return "light"
    return None


def system_scheme(home: Path | None = None, environ: dict | None = None, run=subprocess.run) -> str:
    found = portal_scheme(run)
    if found:
        return found
    env = os.environ if environ is None else environ
    home = Path(home if home is not None else env.get("HOME") or Path.home())
    try:
        found = kde_scheme((Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "kdeglobals").read_text())
    except (OSError, UnicodeDecodeError):
        found = None
    return found or DEFAULT


def resolve(choice: str, *, gaming: bool = False, system=None) -> str:
    """The look to draw: ``dark`` or ``light``.  ``system`` is a callable giving the desktop's."""
    if gaming:
        return "dark"
    choice = normalise(choice) or DEFAULT
    if choice == "system":
        try:
            choice = (system or system_scheme)()
        except Exception:  # noqa: BLE001 -- any trouble reading the desktop means dark
            choice = DEFAULT
    return choice if choice in PALETTES else DEFAULT


def palette(name: str) -> dict:
    return PALETTES.get(name, PALETTES[DEFAULT])


# -- contrast (WCAG 2) --------------------------------------------------------------------------------

def luminance(colour: str) -> float:
    def chan(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def ink_on(background: str) -> str:
    """Caption colour for text drawn on a panel's own background (a placeholder in a preview)."""
    return "#52525b" if luminance(background) > 0.4 else "#a1a1aa"
