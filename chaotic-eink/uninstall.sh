#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Remove Chaotic E-Ink: hands the panel back to the stock app when it is usable, removes
# our units, wrappers, desktop entry, icons and app tree, and only our entries from the
# Claude/Codex config.  Keeps ~/.config/chaotic-eink unless --purge.  --dry-run lists.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="${CHAOTIC_EINK_HOME:+$CHAOTIC_EINK_HOME/share/app}"
APP="${APP:-$HOME/.local/share/chaotic-eink/app}"
[ -d "$APP/chaotic_eink" ] || APP="$HERE"
exec env -u LD_PRELOAD -u LD_LIBRARY_PATH -u PYTHONHOME PYTHONPATH="$APP" PYTHONDONTWRITEBYTECODE=1 \
  /usr/bin/python3 -B -S -P -m chaotic_eink.uninstall "$@"
