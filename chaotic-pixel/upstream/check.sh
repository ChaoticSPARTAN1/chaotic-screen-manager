#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Read-only upstream check (safe any time; also behind `chaotic-pixel upstream_status --check`).
#  1. public repo: compare main (git ls-remote, read-only) with the commit our protocol fork came from;
#  2. jsaux.com guide page: offered PIXEL package version vs upstream/baseline/CURRENT
#     (never ~/homebrew/.../plugin.json, which disappears after the Decky uninstall).
# Exit 0 = no change, 1 = something to review, 2 = could not check.
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="${CHAOTIC_PIXEL_UPSTREAM_REPO:-$HOME/src/JSAUX-PIXEL}"   # your read-only mirror of the public repo
FORK=fb46dc8
CURRENT="$(cat "$HERE/baseline/CURRENT" 2>/dev/null)"
status=0
# ls-remote reads the remote without writing anything into the mirror (the
# update-jsaux-sources.sh owns the mirror; run it, then diff, when this reports a change)
head="$(git ls-remote https://github.com/JSAUX-Open-Source/JSAUX-PIXEL.git refs/heads/main 2>/dev/null | cut -c1-7)"
if [ -z "$head" ]; then
    echo "repo: ls-remote failed (offline?)"; status=2
elif [ "$head" != "$FORK" ]; then
    echo "repo: main is $head (fork taken from $FORK). Update the mirror with update-jsaux-sources.sh, then:"
    echo "  git -C $REPO diff --stat $FORK $head -- protocols/usb decky-plugin/main.py decky-plugin/backend"
    status=1
else
    echo "repo: unchanged ($FORK)"
fi
page="$(curl -sL -m 30 -A 'Mozilla/5.0' https://jsaux.com/pages/steam-machine-faceplate-app-installation-guide 2>/dev/null)"
offered="$(printf '%s' "$page" | grep -oE "JSAUX PIXEL Program Package ?- ?Steam OS ?\(V[0-9.]+\)" | grep -oE 'V[0-9.]+' | head -1)"
if [ -z "$offered" ]; then
    echo "package: could not read the offered version (offline or page changed)"; [ $status -eq 0 ] && status=2
elif [ "${offered%.0}" != "${CURRENT%.0}" ]; then
    echo "package: guide offers $offered, baseline is $CURRENT -> download it and run:"
    echo "  python3 -I $HERE/fingerprint.py --package <zip> --out /tmp/fp-new && python3 $HERE/fingerprint.py --diff $HERE/baseline/$CURRENT /tmp/fp-new --report $HERE/reviews/\$(date +%F)-$offered.md"
    status=1
else
    echo "package: guide offers $offered = baseline $CURRENT"
fi
exit $status
