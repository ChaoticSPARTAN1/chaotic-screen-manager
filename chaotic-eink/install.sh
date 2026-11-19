#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Install Chaotic E-Ink from this repo into ~/.local (or --prefix DIR).
# Copies files only: enables/starts nothing, creates no ownership flag, installs no
# stock-unit drop-in and edits no shared agent/Steam config.  See --help.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
# JSAUX's daemon code is not redistributed: it comes from your official installer zip.
if ! /usr/bin/python3 -B "$HERE/tools/import_jsaux_zip.py" --check >/dev/null 2>&1; then
    /usr/bin/python3 -B "$HERE/tools/import_jsaux_zip.py" --check || true
    echo "Import JSAUX's files first (download the E-Ink installer zip from jsaux.com):" >&2
    echo "  python3 $HERE/tools/import_jsaux_zip.py ~/Downloads/JSAUX-E-INK-V1.3-Installer.zip" >&2
    exit 3
fi
exec env -u LD_PRELOAD -u LD_LIBRARY_PATH -u PYTHONHOME -u PYTHONSTARTUP \
  PYTHONPATH="$HERE" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -S -P -m chaotic_eink.install --repo "$HERE" "$@"
