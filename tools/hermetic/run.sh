#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Run a test command away from the user's logins and from the network:
#   * HOME (XDG base dirs unset, so they follow it), XDG_RUNTIME_DIR, CODEX_HOME,
#     CLAUDE_CONFIG_DIR, the JSAUX Codex override, GNUPGHOME and the D-Bus session and system
#     buses point into a fresh sandbox (no ~/.codex/auth.json, ~/.claude, the desktop keyring,
#     Pixel admin token or live daemon socket is reachable); login/proxy variables and the
#     desktop session (DISPLAY, XAUTHORITY, WAYLAND_DISPLAY, SESSION_MANAGER, XDG_SESSION_*) are
#     dropped;
#   * the command runs in its own network namespace with only a loopback device, so neither the
#     test process nor any daemon it starts can reach another host (or the live daemons' ports),
#     and in its own mount namespace where the live desktop's socket folders (/tmp/.X11-unix,
#     /tmp/.ICE-unix, /run/dbus, /run/user/<uid> ...) are covered by empty ones, so no X server,
#     session or system bus is reachable by absolute path either;
#   * tests/__init__.py adds an in-process guard that reports every attempt and fails the run.
# Usage: tools/hermetic/run.sh <command> [args...]   (the suites' run_tests.sh call it themselves)
# Without user namespaces the run stops, unless CHAOTIC_TESTS_ALLOW_HOST_NETWORK=1 (then only the
# in-process guard protects, and child processes are not isolated).
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
[ $# -gt 0 ] || { echo "usage: $0 <command> [args...]" >&2; exit 2; }
SANDBOX="$(mktemp -d "${TMPDIR:-/tmp}/cht.XXXXXX")"
trap 'rm -rf -- "$SANDBOX"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# keep the real JSAUX package path usable by the tests that compare against it (not a login)
if [ -z "${CHAOTIC_TEST_JSAUX_EINK_ZIP:-}" ] && [ -f "${HOME:-/nonexistent}/Downloads/JSAUX-E-INK-V1.3-Installer.zip" ]; then
  export CHAOTIC_TEST_JSAUX_EINK_ZIP="$HOME/Downloads/JSAUX-E-INK-V1.3-Installer.zip"
fi
# the sandbox variables, computed by the same code the in-process guard uses
eval "$(/usr/bin/python3 -I -B -c '
import importlib.util, shlex, sys
spec = importlib.util.spec_from_file_location("chaotic_hermetic_guard", sys.argv[1])
guard = importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)
from pathlib import Path
for key, value in guard.make_sandbox(Path(sys.argv[2])).items():
    print("export %s=%s" % (key, shlex.quote(value)))
for key in guard.DROP:
    print("unset %s" % key)
' "$HERE/guard.py" "$SANDBOX")"

# the live desktop's socket folders to cover inside the mount namespace (never one holding the sandbox)
MASK=""
for dir in /tmp/.X11-unix /tmp/.ICE-unix /tmp/.XIM-unix /tmp/.font-unix /run/dbus "/run/user/$(id -u)"; do
  [ -d "$dir" ] || continue
  case "$SANDBOX/" in "$dir"/*) continue ;; esac
  case "$PWD/" in "$dir"/*) continue ;; esac
  MASK="$MASK $dir"
done
export CHAOTIC_HERMETIC_MASK="$MASK"

status=0
if unshare --map-current-user --net --mount --keep-caps true 2>/dev/null; then
  export CHAOTIC_TEST_NETNS=1 CHAOTIC_TEST_MOUNTNS=1
  # bring up loopback and cover the desktop's socket folders with the namespaces' own capability,
  # then drop every capability; the command runs as a child of a capability-free shell inside the
  # namespaces, so its parent stays inspectable
  unshare --map-current-user --net --mount --keep-caps /bin/sh -c \
    'ip link set lo up || exit 5
     for dir in $CHAOTIC_HERMETIC_MASK; do mount -t tmpfs -o mode=755,size=64k,nosuid,nodev hermetic "$dir" || exit 5; done
     unset CHAOTIC_HERMETIC_MASK
     exec setpriv --inh-caps=-all --ambient-caps=-all --bounding-set=-all -- /bin/sh -c "\"\$@\"; exit \$?" hermetic "$@"' \
    hermetic "$@" || status=$?
elif unshare --map-current-user --net --keep-caps true 2>/dev/null; then
  echo "hermetic: no mount namespace here; the desktop's socket folders stay visible (the in-process guard still refuses them)" >&2
  export CHAOTIC_TEST_NETNS=1 CHAOTIC_TEST_MOUNTNS=0
  unshare --map-current-user --net --keep-caps /bin/sh -c \
    'ip link set lo up && exec setpriv --inh-caps=-all --ambient-caps=-all --bounding-set=-all -- /bin/sh -c "\"\$@\"; exit \$?" hermetic "$@"' \
    hermetic "$@" || status=$?
elif [ "${CHAOTIC_TESTS_ALLOW_HOST_NETWORK:-}" = "1" ]; then
  echo "hermetic: no network namespace here; child processes are NOT network-isolated" >&2
  export CHAOTIC_TEST_NETNS=0 CHAOTIC_TEST_MOUNTNS=0
  "$@" || status=$?
else
  echo "hermetic: cannot create a network namespace (unshare --user --net); refusing to run." >&2
  echo "hermetic: set CHAOTIC_TESTS_ALLOW_HOST_NETWORK=1 to run with the in-process guard only." >&2
  exit 4
fi
if [ -s "$SANDBOX/network-violations.log" ]; then
  echo "*** NETWORK GUARD: the run tried to leave this machine:" >&2
  cat "$SANDBOX/network-violations.log" >&2
  [ "$status" -ne 0 ] || status=3
fi
exit "$status"
