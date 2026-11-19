#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Remove Chaotic Screen Manager (all parts), giving the panels back to the stock JSAUX apps
# where they are installed.  Your settings stay in ~/.config unless --purge.
#
#   ./uninstall.sh [--dry-run] [--purge] [--yes]
#
# Never touches Decky Loader.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
DRY=0; PURGE=0; YES=0
for a in "$@"; do
    case "$a" in
        --dry-run) DRY=1 ;; --purge) PURGE=1 ;; --yes|-y) YES=1 ;;
        -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $a" >&2; exit 2 ;;
    esac
done
run() { echo "+ $*"; [ "$DRY" = 1 ] || "$@" || echo "  (continuing)"; }
if [ "$YES" != 1 ] && [ "$DRY" != 1 ]; then
    printf 'Remove Chaotic Screen Manager (E-Ink, Pixel, launcher)? [y/N] '
    read -r answer </dev/tty || answer=""
    case "$answer" in y|Y|yes|YES) ;; *) echo "Nothing changed."; exit 0 ;; esac
fi
BIN="$HOME/.local/bin"

if [ -x "$BIN/chaotic-launcher" ]; then
    echo "== launcher"
    run "$BIN/chaotic-launcher" steam-shortcut uninstall
    run "$HERE/chaotic-launcher/uninstall.sh"
fi
if [ -x "$BIN/chaotic-pixel" ]; then
    echo "== Pixel"
    run "$BIN/chaotic-pixel" hooks_uninstall --confirm
    run "$BIN/chaotic-pixel" mcp_unregister --confirm
    run "$BIN/chaotic-pixel" handback --confirm
    if [ "$PURGE" = 1 ]; then
        run "$BIN/chaotic-pixel" app_uninstall --purge --confirm
    else
        run "$BIN/chaotic-pixel" app_uninstall --confirm
    fi
fi
if [ -x "$BIN/chaotic-eink" ]; then
    echo "== E-Ink"
    if [ "$DRY" = 1 ]; then
        run "$HERE/chaotic-eink/uninstall.sh" --dry-run
    elif [ "$PURGE" = 1 ]; then
        run "$HERE/chaotic-eink/uninstall.sh" --purge
    else
        run "$HERE/chaotic-eink/uninstall.sh"
    fi
fi
echo "Done.$( [ "$DRY" = 1 ] && echo ' (dry run: nothing was changed)')"
