# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Open the web UI in a window: qml6 + QtWebEngine, else Chrome (flatpak) --app, else xdg-open.

    launch.py [--shell=auto|qml|chrome|browser] [--url URL] [--theme=dark|light|system] [--print]
Single instance via a lock file in the runtime dir.
The look comes from the shared Chaotic theme file, else settings.ui_theme (ui/theme.py; it resolves
"system"; Gaming Mode, a gamescope session, is always dark) and
reaches the page as ?theme=dark|light (plus &gaming=1 under gamescope) so it paints in that look at once;
the QML window gets the matching background via --window-color.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

HERE = Path(__file__).resolve().parent
QML = HERE / "shell" / "Main.qml"


def themed_url(url: str, look: str, gaming: bool) -> str:
    """``url`` with ?theme=<look> (and gaming=1), replacing any theme/gaming already there."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("theme", "gaming")]
    query.append(("theme", look))
    if gaming:
        query.append(("gaming", "1"))
    return urlunsplit(parts._replace(query=urlencode(query)))


def candidates(url: str, state_dir: Path, look: str = "dark") -> list[tuple[str, list[str]]]:
    from chaotic_pixel.ui import theme
    out = []
    if shutil.which("qml6") and QML.exists():
        color = theme.WINDOW_COLOR.get(look, theme.WINDOW_COLOR["dark"])
        out.append(("qml", ["qml6", str(QML), "--", f"--window-color={color}", url]))
    if shutil.which("flatpak"):
        out.append(("chrome", ["flatpak", "run", "com.google.Chrome", f"--app={url}",
                               f"--user-data-dir={state_dir / 'chrome'}", "--start-fullscreen"]))
    if shutil.which("xdg-open"):
        out.append(("browser", ["xdg-open", url]))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shell", default="auto", choices=["auto", "qml", "chrome", "browser"])
    ap.add_argument("--url")
    ap.add_argument("--theme", choices=["dark", "light", "system"],
                    help="look for this window only (default: the shared Chaotic look)")
    ap.add_argument("--print", action="store_true", help="print the chosen command and exit")
    a = ap.parse_args(argv)
    sys.path.insert(0, str(HERE.parents[1]))
    from chaotic_pixel.paths import Paths
    from chaotic_pixel.ui import theme
    paths = Paths.from_env().ensure()
    gaming = theme.gaming_mode()
    look = theme.resolve(a.theme or theme.read_setting(paths.config_file, paths.shared_theme_file))
    url = themed_url(a.url or f"{paths.base_url}/ui/", look, gaming)
    cands = candidates(url, paths.state_dir, look)
    if a.shell != "auto":
        cands = [c for c in cands if c[0] == a.shell]
    if not cands:
        print("no UI shell available (qml6, flatpak Chrome, xdg-open); open " + url, file=sys.stderr)
        return 1
    kind, cmd = cands[0]
    if a.print:
        print(kind, " ".join(cmd))
        return 0
    lock = open(paths.runtime_dir / "ui.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Chaotic Pixel UI is already open", file=sys.stderr)
        return 0
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--enable-gamepad-extensions")
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    raise SystemExit(main())
