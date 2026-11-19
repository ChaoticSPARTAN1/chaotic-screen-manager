# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Entry stub: ``python3 -s -E main.py <args>`` (the launcher execs this).

Any failure before the daemon is ready writes ``~/.local/state/chaotic-pixel/last-start-failed``
and exits 70, so the launcher drops its interpreter cache and re-probes next time.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _stamp_failure(exc: BaseException) -> None:
    state = os.environ.get("CHAOTIC_PIXEL_HOME")
    state = os.path.join(state, "state") if state else os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local/state"), "chaotic-pixel")
    try:
        os.makedirs(state, exist_ok=True)
        with open(os.path.join(state, "last-start-failed"), "w") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {sys.executable} {type(exc).__name__}: {exc}\n")
        counter = os.path.join(state, "start-failures")
        try:
            n = int(open(counter).read().strip() or 0)
        except (OSError, ValueError):
            n = 0
        with open(counter, "w") as f:
            f.write(f"{n + 1}\n")
    except OSError:
        pass


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "hook":
        # fast path: agent hooks must not pay for importing the whole op registry
        from chaotic_pixel.hooks.hook import main as hook_main
        return hook_main(sys.argv[2])
    is_daemon = len(sys.argv) > 1 and sys.argv[1] == "daemon"
    try:
        from chaotic_pixel.cli import main as cli_main
    except BaseException as exc:  # broken interpreter / stdlib: tell the launcher
        _stamp_failure(exc)
        print(f"chaotic-pixel: cannot start: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 70
    if not is_daemon:
        return cli_main()
    try:
        return cli_main()
    except SystemExit:
        raise
    except BaseException as exc:
        _stamp_failure(exc)
        raise


if __name__ == "__main__":
    sys.exit(main())
