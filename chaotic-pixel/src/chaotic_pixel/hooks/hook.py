# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""``chaotic-pixel hook claude|codex``: map a hook payload to ``agent_event`` without ever
slowing the agent down.

Read stdin to EOF, map, then fork once. The parent exits 0 at once with no output. The child
calls setsid(), points fds 0-2 at /dev/null and closes every other fd *before* doing anything
else -- Claude Code and Codex wait until the hook's stdio pipes reach EOF, not just until the
process exits -- then posts to the daemon with a 300 ms timeout. The hook can never block or
alter a turn; every error is swallowed.
"""

from __future__ import annotations

import json
import os
import sys

POST_TIMEOUT_S = 0.3


def _base_url() -> str:
    port = os.environ.get("CHAOTIC_PIXEL_PORT") or ("39157" if os.environ.get("CHAOTIC_PIXEL_HOME") else "39152")
    return f"http://127.0.0.1:{port}"


def _detach() -> bool:
    """Fork; returns True in the child (fully detached), False in the parent."""
    try:
        pid = os.fork()
    except OSError:
        return False
    if pid:
        return False
    try:
        os.setsid()
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
        os.closerange(3, 65536)
    except OSError:
        pass
    return True


def _post(event: dict) -> None:
    import urllib.request
    from ..api.client import open_bytes
    req = urllib.request.Request(f"{_base_url()}/v1/op/agent_event", data=json.dumps(event).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        open_bytes(req, POST_TIMEOUT_S)
    except Exception:
        pass


def main(target: str) -> int:
    try:
        raw = sys.stdin.buffer.read()
        payload = json.loads(raw.decode("utf-8", "replace") or "{}")
        if not isinstance(payload, dict):
            return 0
        from ..data.agents import map_hook
        event = map_hook(target, payload)
    except Exception:
        return 0
    if event is None:
        return 0
    sys.stdout.flush()
    if _detach():
        try:
            _post(event)
        finally:
            os._exit(0)
    return 0
