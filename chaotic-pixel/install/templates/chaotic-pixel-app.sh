#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Chaotic Pixel desktop / Gaming-Mode app (installed as ~/.local/bin/chaotic-pixel-app).
# Clears what a Steam shortcut injects, makes sure the daemon runs, then opens the UI shell:
# qml6 + QtWebEngine, else Chrome (flatpak) --app, else xdg-open.  --shell=qml|chrome|browser forces one.
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH PYTHONHOME PYTHONSTARTUP
PATH="${PATH:-/usr/local/bin:/usr/bin:/bin}"
export PATH
if [ -x /usr/bin/systemctl ] && ! /usr/bin/systemctl --user is-active --quiet chaotic-pixel.service; then
    /usr/bin/systemctl --user start chaotic-pixel.service 2>/dev/null
    sleep 1
fi
PY="$(sed -n 1p "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/chaotic-pixel/python" 2>/dev/null)"
[ -x "$PY" ] || PY=/usr/bin/python3
exec "$PY" -s -E "@APP_CURRENT@/src/chaotic_pixel/ui/launch.py" "$@"
