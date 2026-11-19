# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The installer's look: dark (default) and light palettes, and which one to use.

The theme setting is shared by every Chaotic window: $XDG_CONFIG_HOME/chaotic/theme.json holds
{"theme": "dark" | "light" | "system"}.  The installer runs before anything is installed, so it only
reads that file when it is there (a re-install); the choice made on the Options page is written by
setup.sh (--theme), through ``python3 -m chaotic_installer.theme set <value>``.

"system" follows the desktop's colour scheme (freedesktop portal, then KDE's kdeglobals) and falls
back to dark.  Gaming Mode always uses dark.  Anything unreadable or invalid means dark.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from .checks import gaming_mode

THEMES = ("dark", "light", "system")
DEFAULT = "dark"
LABELS = {"dark": "Dark", "light": "Light", "system": "System"}

# Every colour the installer window draws.  Keys:
#   BG/SIDEBAR/TILE/TILE_HI   surfaces (page, sidebar, cards, secondary buttons)
#   EDGE        decorative card and image frames      CONTROL  unchecked boxes, pending step rings (3:1)
#   STAGE       the neutral stage behind the panel glyph art (the art itself is never recoloured)
#   ACCENT      brand orange: primary button fill      ON_ACCENT  text/number drawn on ACCENT
#   MARK        checked boxes, progress, active step   ON_MARK    tick drawn on MARK
#   FOCUS       keyboard focus ring of cards           RING       focus ring of buttons
#   TEXT/MUTED/FAINT  text levels (all >= 4.5:1 on every surface)
#   GOOD/WARN_C/BAD   status colours (text and icon fills)   ON_STATUS  tick/cross on them
#   HOVER       colour mixed into a button on hover    GHOST_HI   hover fill of ghost buttons
#   LOG_BG/LOG_FG  the install log                     CHAOS      the wordmark gradient (brand)
#   PRIMARY_EDGE   1 = a thin dark edge on the primary button (light: ACCENT on BG is under 3:1)
DARK = {
    "BG": "#0f0f16", "SIDEBAR": "#13131c", "TILE": "#1a1a24", "TILE_HI": "#22222f",
    "EDGE": "#2c2c3a", "CONTROL": "#6b6b76", "STAGE": "#1a1a24",
    "ACCENT": "#f97316", "ON_ACCENT": "#1a0d05", "MARK": "#f97316", "ON_MARK": "#0f0f16",
    "FOCUS": "#f97316", "RING": "#f5f5f4",
    "TEXT": "#f5f5f4", "MUTED": "#a1a1aa", "FAINT": "#8a8a96",
    "GOOD": "#22c55e", "WARN_C": "#f59e0b", "BAD": "#ef4444", "ON_STATUS": "#0f0f16",
    "HOVER": "#ffffff", "GHOST_HI": "#1a1a24",
    "LOG_BG": "#0a0a10", "LOG_FG": "#c9c9d1",
    "CHAOS": ("#fb923c", "#ef4444", "#c026d3"), "PRIMARY_EDGE": 0,
}
LIGHT = {
    "BG": "#f6f5f2", "SIDEBAR": "#ecebe6", "TILE": "#ffffff", "TILE_HI": "#e7e5df",
    "EDGE": "#d6d3cc", "CONTROL": "#8a847e", "STAGE": "#e7e5df",
    "ACCENT": "#f97316", "ON_ACCENT": "#1a0d05", "MARK": "#c2410c", "ON_MARK": "#ffffff",
    "FOCUS": "#c2410c", "RING": "#1c1917",
    "TEXT": "#1c1917", "MUTED": "#57534e", "FAINT": "#6b6560",
    "GOOD": "#15803d", "WARN_C": "#b45309", "BAD": "#b91c1c", "ON_STATUS": "#ffffff",
    "HOVER": "#000000", "GHOST_HI": "#e7e5df",
    "LOG_BG": "#fbfaf7", "LOG_FG": "#292524",
    "CHAOS": ("#fb923c", "#ef4444", "#c026d3"), "PRIMARY_EDGE": 1,
}
PALETTES = {"dark": DARK, "light": LIGHT}


# ---- the setting ------------------------------------------------------------------------------

def config_path(environ=None) -> Path:
    env = os.environ if environ is None else environ
    base = env.get("XDG_CONFIG_HOME") or str(Path(env.get("HOME") or Path.home()) / ".config")
    return Path(base) / "chaotic" / "theme.json"


def valid(value) -> str:
    """``value`` when it is a known theme setting, else the default (dark)."""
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


def read_setting(path: Path | None = None) -> str:
    doc = _read_theme_file(Path(path or config_path()))
    return valid(doc.get("theme") if isinstance(doc, dict) else None)


def write_setting(value: str, path: Path | None = None) -> Path:
    """Save the setting (other keys in the file are kept).  Raises ValueError for an unknown value."""
    if value not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}")
    path = Path(path or config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = _read_theme_file(path)
    if not isinstance(doc, dict):
        doc = {}
    doc["theme"] = value
    fd, tmp = tempfile.mkstemp(prefix=".theme-", dir=str(path.parent))
    try:
        umask = os.umask(0)
        os.umask(umask)
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o666 & ~umask)   # a normal config file (mkstemp makes 0600)
            json.dump(doc, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


# ---- 'system' -----------------------------------------------------------------------------------

def _portal(run) -> str | None:
    try:
        r = run(["gdbus", "call", "--session", "--timeout", "2", "--dest", "org.freedesktop.portal.Desktop",
                 "--object-path", "/org/freedesktop/portal/desktop", "--method",
                 "org.freedesktop.portal.Settings.ReadOne", "org.freedesktop.appearance", "color-scheme"],
                capture_output=True, text=True, timeout=3, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"uint32 (\d+)", r.stdout or "") if r.returncode == 0 else None
    return {"1": "dark", "2": "light"}.get(m.group(1)) if m else None    # 0 = no preference


def _kdeglobals(path: Path) -> str | None:
    """[Colors:Window] BackgroundNormal=r,g,b: a dark window background means a dark scheme."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == "[Colors:Window]" and line.startswith("BackgroundNormal="):
            try:
                r, g, b = (int(x) for x in line.split("=", 1)[1].split(",")[:3])
            except ValueError:
                return None
            return "dark" if (0.2126 * r + 0.7152 * g + 0.0722 * b) < 128 else "light"
    return None


def detect_system(environ=None, run=subprocess.run) -> str | None:
    """The desktop's preference ('dark' / 'light'), or None when it can't be told."""
    env = os.environ if environ is None else environ
    found = _portal(run)
    if found:
        return found
    base = env.get("XDG_CONFIG_HOME") or str(Path(env.get("HOME") or Path.home()) / ".config")
    return _kdeglobals(Path(base) / "kdeglobals")


def resolve(setting: str, environ=None, run=subprocess.run) -> str:
    """The palette to draw with ('dark' / 'light') for a setting.  Gaming Mode is always dark."""
    setting = valid(setting)
    if gaming_mode(environ):
        return "dark"
    if setting == "system":
        return detect_system(environ, run) or "dark"
    return setting


# ---- contrast (WCAG 2) --------------------------------------------------------------------------

def luminance(color: str) -> float:
    def ch(v: int) -> float:
        c = v / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# ---- command line (used by setup.sh) ------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["get"]:
        print(read_setting())
        return 0
    if len(argv) == 2 and argv[0] == "set":
        try:
            print(f"theme: {argv[1]} ({write_setting(argv[1])})".replace(str(Path.home()), "~"))
        except (ValueError, OSError) as error:
            print(f"theme not saved: {error}", file=sys.stderr)
            return 2
        return 0
    print("usage: python3 -m chaotic_installer.theme get | set dark|light|system", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
