#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Install the pinned private CPython into ~/.local/share/chaotic-pixel/runtime/python.
# Plain POSIX sh + curl + sha256sum + tar: it must work when no Python works at all.
# Test hook: CHAOTIC_PIXEL_RUNTIME_TARBALL=<local file> skips the download (hash still checked
# against CHAOTIC_PIXEL_RUNTIME_SHA256 if set, else the lock file).
set -eu
DATA="${CHAOTIC_PIXEL_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/chaotic-pixel}"
STATE="${CHAOTIC_PIXEL_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/chaotic-pixel}"
LOCK="${CHAOTIC_PIXEL_RUNTIME_LOCK:-$DATA/runtime/python-runtime.lock}"
[ -f "$LOCK" ] || LOCK="$(dirname "$0")/python-runtime.lock"
URL="$(sed -n 's/^URL=//p' "$LOCK")"
SHA="${CHAOTIC_PIXEL_RUNTIME_SHA256:-$(sed -n 's/^SHA256=//p' "$LOCK")}"
DEST="$DATA/runtime/python"
WORK="$DATA/runtime/.bootstrap.$$"
mkdir -p "$WORK" "$STATE"
trap 'rm -rf "$WORK"' EXIT
TARBALL="${CHAOTIC_PIXEL_RUNTIME_TARBALL:-}"
if [ -z "$TARBALL" ]; then
    TARBALL="$WORK/python.tar.gz"
    curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 --max-time 600 -o "$TARBALL" "$URL"
fi
GOT="$(sha256sum "$TARBALL" | cut -d' ' -f1)"
if [ "$GOT" != "$SHA" ]; then
    echo "bootstrap-python: SHA-256 mismatch ($GOT != $SHA); refusing" >&2
    exit 1
fi
mkdir -p "$WORK/x"
tar -xzf "$TARBALL" -C "$WORK/x"
[ -x "$WORK/x/python/bin/python3" ] || { echo "bootstrap-python: tarball has no python/bin/python3" >&2; exit 1; }
"$WORK/x/python/bin/python3" -c 'import sys,termios,json,ssl,zoneinfo,ctypes,http.server,tomllib' \
    || { echo "bootstrap-python: unpacked interpreter fails the probe" >&2; exit 1; }
printf 'VERSION=%s\nSHA256=%s\n' "$(sed -n 's/^VERSION=//p' "$LOCK")" "$SHA" > "$WORK/x/python/.chaotic-runtime"
rm -rf "$DEST.old"
[ -d "$DEST" ] && mv "$DEST" "$DEST.old"
mv "$WORK/x/python" "$DEST"
rm -rf "$DEST.old"
rm -f "$STATE/BROKEN" "${XDG_RUNTIME_DIR:-/nonexistent}/chaotic-pixel/python" "$HOME/.cache/chaotic-pixel/python"
echo "bootstrap-python: installed $(sed -n 's/^VERSION=//p' "$LOCK") into $DEST"
