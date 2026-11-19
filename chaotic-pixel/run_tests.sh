#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Hardware-free tests with a private HOME and no network (tools/hermetic/run.sh), no bytecode.
# Usage: ./run_tests.sh [unittest args, e.g. -k scheduler or tests.test_daemon]
cd "$(dirname "$0")" || exit 1
[ -n "${CHAOTIC_TEST_SANDBOX:-}" ] || exec ../tools/hermetic/run.sh "$PWD/run_tests.sh" "$@"
[ $# -eq 0 ] && set -- discover -s tests -t .
PYTHONDONTWRITEBYTECODE=1 exec /usr/bin/python3 -B -m unittest "$@"
