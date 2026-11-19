#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Install the Chaotic launcher (one app for both faceplates) under $HOME only.
# The Steam / Gaming Mode shortcut is a separate step:
#   chaotic-launcher steam-shortcut install --dry-run   (then without --dry-run, from Desktop Mode)
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/.local/share/chaotic-launcher/app"
BIN="$HOME/.local/bin"
ICONS="$HOME/.local/share/icons/hicolor"
PY=/usr/bin/python3

"$PY" -I -c 'import tkinter' 2>/dev/null || echo "warning: tkinter missing; the launcher window cannot open" >&2

rm -rf "$APP.new"
mkdir -p "$APP.new" "$BIN" "$ICONS/256x256/apps" "$ICONS/scalable/apps" "$HOME/.local/share/applications"
cp -r "$HERE/chaotic_launcher" "$APP.new/"
find "$APP.new" -name __pycache__ -type d -prune -exec rm -rf {} +
rm -rf "$APP"
mv "$APP.new" "$APP"

cat > "$BIN/chaotic-launcher" <<WRAP
#!/bin/sh
# Chaotic launcher: one window for the E-Ink and Pixel faceplates (installed by chaotic-launcher/install.sh)
exec env -u LD_PRELOAD -u LD_LIBRARY_PATH -u PYTHONHOME -u PYTHONSTARTUP PYTHONPATH="$APP" PYTHONNOUSERSITE=1 \\
    PYTHONDONTWRITEBYTECODE=1 $PY -B -S -P -m chaotic_launcher "\$@"
WRAP
chmod 755 "$BIN/chaotic-launcher"

env -u PYTHONHOME -u PYTHONSTARTUP PYTHONPATH="$APP" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 "$PY" -B -S -P -c '
import sys
from chaotic_launcher import art
open(sys.argv[1], "w").write(art.icon())' "$ICONS/scalable/apps/chaotic.svg"
if command -v rsvg-convert >/dev/null; then
    rsvg-convert -w 256 -h 256 "$ICONS/scalable/apps/chaotic.svg" -o "$ICONS/256x256/apps/chaotic.png"
fi

cat > "$HOME/.local/share/applications/chaotic.desktop" <<DESK
[Desktop Entry]
Type=Application
Version=1.0
Name=Chaotic Screen Manager
GenericName=Faceplate control
Comment=E-Ink and Pixel faceplates in one place (Decky-free)
Exec="$BIN/chaotic-launcher" --windowed
Icon=chaotic
StartupWMClass=chaotic-launcher
Terminal=false
Categories=Utility;Settings;HardwareSettings;
Keywords=JSAUX;E-Ink;PIXEL;LED;faceplate;
Actions=eink;pixel;

[Desktop Action eink]
Name=Open E-Ink controls
Exec="$BIN/chaotic-eink-app" --menu

[Desktop Action pixel]
Name=Open Pixel controls
Exec="$BIN/chaotic-pixel-app"
DESK
command -v update-desktop-database >/dev/null && update-desktop-database -q "$HOME/.local/share/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$ICONS" 2>/dev/null || true
echo "installed: $BIN/chaotic-launcher ($(cat "$HERE/chaotic_launcher/__init__.py" | sed -n 's/^VERSION = "\(.*\)"/\1/p'))"
