#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Chaotic Pixel launcher (installed as ~/.local/bin/chaotic-pixel).
# Picks a working Python (private runtime first), caches the choice with a liveness check,
# and self-heals when no interpreter works. Plain POSIX sh: it must run with no Python at all.

# 1. drop what a Steam shortcut launch injects
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH PYTHONHOME PYTHONSTARTUP

# 2. defaults for scrubbed callers (Codex passes only an allowlist to stdio MCP servers)
PATH="${PATH:-/usr/local/bin:/usr/bin:/bin}"
if [ -z "$HOME" ] && [ -x /usr/bin/getent ] && [ -x /usr/bin/id ]; then
    HOME="$(/usr/bin/getent passwd "$(/usr/bin/id -u)" | cut -d: -f6)"
fi
HOME="${HOME:-@HOME@}"
if [ -z "$XDG_RUNTIME_DIR" ] && [ -x /usr/bin/id ]; then XDG_RUNTIME_DIR="/run/user/$(/usr/bin/id -u)"; fi
DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
export PATH HOME XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS

APP="${CHAOTIC_PIXEL_APP:-@APP_CURRENT@}/src/main.py"
DATA="${CHAOTIC_PIXEL_DATA:-@DATA_DIR@}"
STATE="${CHAOTIC_PIXEL_STATE:-@STATE_DIR@}"
mkdir -p "$STATE" 2>/dev/null

CACHE_DIR="$XDG_RUNTIME_DIR/chaotic-pixel"
if ! mkdir -p "$CACHE_DIR" 2>/dev/null || [ ! -w "$CACHE_DIR" ]; then
    CACHE_DIR="$HOME/.cache/chaotic-pixel"
    mkdir -p "$CACHE_DIR" 2>/dev/null
fi
CACHE="$CACHE_DIR/python"

PROBE='import sys,termios,json,ssl,zoneinfo,ctypes,http.server,tomllib; sys.exit(0 if sys.version_info>=(3,11) else 1)'

build_id() { sed -n 's/^BUILD_ID=//p' /etc/os-release 2>/dev/null | tr -d '"'; }
key_of() { [ -e "$1" ] && echo "$(build_id):$(/usr/bin/stat -L -c %i:%Y "$1" 2>/dev/null)"; }

# 4. cached choice, used only if the key matches, no failed start is stamped, and it still runs
PY=""
if [ -f "$CACHE" ] && [ ! -f "$STATE/last-start-failed" ]; then
    CPY="$(sed -n 1p "$CACHE")"
    CKEY="$(sed -n 2p "$CACHE")"
    if [ -n "$CPY" ] && [ "$(key_of "$CPY")" = "$CKEY" ] && "$CPY" -c 0 >/dev/null 2>&1; then
        PY="$CPY"
    fi
fi
if [ -z "$PY" ]; then
    rm -f "$CACHE"
    for cand in "$CHAOTIC_PIXEL_PYTHON" "$DATA/runtime/python/bin/python3" /usr/bin/python3; do
        [ -n "$cand" ] && [ -x "$cand" ] || continue
        if "$cand" -c "$PROBE" >/dev/null 2>&1; then
            PY="$cand"
            printf '%s\n%s\n' "$PY" "$(key_of "$PY")" > "$CACHE" 2>/dev/null
            rm -f "$STATE/last-start-failed" "$STATE/BROKEN"
            break
        fi
    done
fi

# 6. nothing works: mark BROKEN, notify, start the shell-only bootstrap (at most every 6 h)
if [ -z "$PY" ]; then
    date > "$STATE/BROKEN" 2>/dev/null
    if [ "$1" = "daemon" ]; then
        n="$(cat "$STATE/start-failures" 2>/dev/null || echo 0)"
        echo $((n + 1)) > "$STATE/start-failures" 2>/dev/null
    fi
    if [ -x /usr/bin/notify-send ]; then
        /usr/bin/notify-send -a "Chaotic Pixel" "Chaotic Pixel cannot start" \
            "No working Python found; a repair is running. Manual switch back: systemctl --user disable --now chaotic-pixel; systemctl --user enable --now jsaux-matrix-hub" 2>/dev/null
    fi
    STAMP="$STATE/bootstrap.stamp"
    if [ ! -f "$STAMP" ] || [ -n "$(find "$STAMP" -mmin +360 2>/dev/null)" ]; then
        touch "$STAMP"
        BOOT="$HOME/.local/bin/chaotic-pixel-bootstrap-python"
        if [ -x "$BOOT" ]; then
            if [ -x /usr/bin/systemd-run ]; then
                /usr/bin/systemd-run --user --collect --quiet --unit=chaotic-pixel-bootstrap "$BOOT" 2>/dev/null \
                    || setsid nohup "$BOOT" >/dev/null 2>&1 &
            else
                setsid nohup "$BOOT" >/dev/null 2>&1 &
            fi
        fi
    fi
    echo "chaotic-pixel: no working Python interpreter (see $STATE/BROKEN)" >&2
    exit 78
fi

# 5. hand over to Python (nothing runs after a failed exec; main.py stamps start failures)
exec "$PY" -s -E "$APP" "$@"
