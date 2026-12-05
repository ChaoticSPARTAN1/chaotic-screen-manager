#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Install Chaotic Pixel from this checkout into $HOME (nothing outside /home).
#
#   ./install.sh --dry-run            show every file and command, change nothing
#   ./install.sh --prefix /tmp/x      install into a scratch HOME (tests, rehearsals)
#   ./install.sh                      install for real; the unit is NOT enabled
#   ./install.sh --enable             also enable and (re)start the service with the installed build
#   ./install.sh --allow-real-systemd with --prefix (or a dev instance): really run systemctl --user
#                                     (refused by default: a scratch prefix shares the live user manager)
#   ./install.sh --no-runtime         skip the pinned private CPython download (default: installed;
#                                     offline -> system Python, doctor warns "private runtime missing")
#
# Never touches owner.json / the take-over marker, stock JSAUX files, Decky, or shared global
# files (~/.claude*, ~/.codex/*, shortcuts.vdf): those are separate commands.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
ARGS="--confirm"
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) ARGS="$ARGS --dry-run" ;;
        --enable) ARGS="$ARGS --enable" ;;
        --no-runtime) ARGS="$ARGS --no-runtime" ;;
        --allow-real-systemd) ARGS="$ARGS --allow-real-systemd" ;;
        --prefix) shift; mkdir -p "$1"; HOME="$(cd "$1" && pwd)"; export HOME
                  unset XDG_CONFIG_HOME XDG_STATE_HOME XDG_DATA_HOME XDG_CACHE_HOME CHAOTIC_PIXEL_HOME ;;
        -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "unknown option $1" >&2; exit 2 ;;
    esac
    shift
done
PY="${CHAOTIC_PIXEL_PYTHON:-/usr/bin/python3}"
exec "$PY" -B -s -E "$HERE/src/main.py" app_install --source "$HERE" $ARGS
