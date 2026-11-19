#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Remove the Chaotic launcher.  Run `chaotic-launcher steam-shortcut uninstall` FIRST if the
# Gaming Mode shortcut was added (it needs the launcher installed to find its own entry).
set -eu
rm -f "$HOME/.local/bin/chaotic-launcher" "$HOME/.local/share/applications/chaotic.desktop" \
      "$HOME/.local/share/icons/hicolor/256x256/apps/chaotic.png" "$HOME/.local/share/icons/hicolor/scalable/apps/chaotic.svg"
rm -rf "$HOME/.local/share/chaotic-launcher" "${XDG_STATE_HOME:-$HOME/.local/state}/chaotic-launcher"
echo "Chaotic launcher removed (the E-Ink and Pixel apps are untouched)"
