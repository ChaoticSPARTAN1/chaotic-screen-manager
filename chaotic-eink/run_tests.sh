#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Run the hardware-free test suite exactly like production runs code:
#   1. install the repo into a scratch prefix (never ~/.local),
#   2. build the cp3XY runtime site there offline (vendored wheels only),
#   3. run unittest on that site with -B -S -P (no OS site-packages, no bytecode).
# Usage: ./run_tests.sh [unittest args, e.g. -k scheduler or tests.test_wheel_fetch]
# Teardown (/tmp is RAM on SteamOS): every run gets a fresh mktemp prefix that is
# removed on exit, and the tests' own temp dirs (tempfile.*) live under "$PREFIX/tmp", so
# nothing is left behind.  Set CHAOTIC_EINK_TEST_PREFIX to reuse/keep a prefix for
# debugging (its tmp/ is still removed); CHAOTIC_EINK_TEST_ROOT picks where fresh prefixes go.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
# private HOME (no real Codex/Claude logins, the desktop keyring or live daemons) and no network:
# tools/hermetic/run.sh re-runs this script inside its sandbox
[ -n "${CHAOTIC_TEST_SANDBOX:-}" ] || exec "$HERE/../tools/hermetic/run.sh" "$HERE/run_tests.sh" "$@"
if [ -n "${CHAOTIC_EINK_TEST_PREFIX:-}" ]; then
  PREFIX="$CHAOTIC_EINK_TEST_PREFIX"
  mkdir -p "$PREFIX"
  trap 'rm -rf -- "$PREFIX/tmp"' EXIT
else
  PREFIX="$(mktemp -d "${CHAOTIC_EINK_TEST_ROOT:-${TMPDIR:-/tmp}}/chaotic-eink-test-XXXXXX")"
  trap 'rm -rf -- "$PREFIX"' EXIT
fi
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$PREFIX/tmp"
export CHAOTIC_EINK_TEST_PREFIX="$PREFIX"
env -u LD_PRELOAD -u LD_LIBRARY_PATH PYTHONPATH="$HERE" PYTHONDONTWRITEBYTECODE=1 \
  /usr/bin/python3 -B -S -P -m chaotic_eink.install --repo "$HERE" --prefix "$PREFIX/base" --no-units >/dev/null
SITE="$(cd / && env CHAOTIC_EINK_HOME="$PREFIX/base" CHAOTIC_EINK_OFFLINE=1 PYTHONPATH="$PREFIX/base/share/app" \
  PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -S -P -c \
  'from chaotic_eink import runtime; print(runtime.ensure_runtime("app").site)' 2>/dev/null)"
cd "$HERE"
[ $# -eq 0 ] && set -- discover -s tests -t .
env -u LD_PRELOAD -u LD_LIBRARY_PATH -u CHAOTIC_EINK_HOME PYTHONPATH="$SITE:$HERE" PYTHONDONTWRITEBYTECODE=1 \
  TMPDIR="$PREFIX/tmp" CHAOTIC_EINK_TEST=1 CHAOTIC_EINK_TEST_SITE="$SITE" CHAOTIC_EINK_REPO_DIR="$HERE" \
  /usr/bin/python3 -B -S -P -m unittest "$@"
