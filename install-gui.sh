#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Chaotic Installer: the guided setup window (double-click "Install Chaotic.desktop", or run this).
HERE="$(cd "$(dirname "$0")" && pwd)"
# -B -S -P + PYTHONNOUSERSITE: stdlib + our own package only (the current folder is never on sys.path).
exec env -u LD_PRELOAD -u LD_LIBRARY_PATH -u PYTHONHOME -u PYTHONPATH -u PYTHONSTARTUP PYTHONDONTWRITEBYTECODE=1 \
    PYTHONNOUSERSITE=1 PYTHONPATH="$HERE/installer" /usr/bin/python3 -B -S -P -m chaotic_installer "$@"
