# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Per-boot admin token for the ops that change WHICH code or executable runs.

Why: the HTTP API listens on 127.0.0.1 without accounts, so any local process can reach it:
a flatpak app sharing the host network namespace, or another user on the machine. ``confirm:
true`` is only a field in the JSON body, so it protects against accidents, not against such a
caller. Ops flagged ``admin`` in the registry (setting the Codex binary, installing or rolling
back the app, re-bootstrapping the private runtime, importing a whole config, vendoring a Codex
binary, writing MCP/hook entries that other programs execute) could otherwise make the daemon
run a program of the caller's choice outside any sandbox.

Design:

* At start the daemon makes a random token (``secrets.token_urlsafe``) and writes it to
  ``<runtime_dir>/admin-token``: mode 0600 in a 0700 directory. In production
  ``runtime_dir`` is ``$XDG_RUNTIME_DIR/chaotic-pixel`` (``/run/user/<uid>``), which is
  private to the user and not visible inside flatpak sandboxes (they get their own
  ``XDG_RUNTIME_DIR``). The token changes on every daemon start and the file is removed at
  shutdown.
* Over HTTP an ``admin`` op is refused (403 ``admin_token_required``) unless the request
  carries ``X-Chaotic-Token: <token>``; the comparison is constant-time.
* The CLI and the MCP server run as the same user: they run ``local`` ops in their own
  process (no HTTP, no token needed) and, for the non-local admin ops, read the token file and
  send the header (see :func:`read`). The web UI uses none of the admin ops, so it never sees
  the token.
"""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

HEADER = "X-Chaotic-Token"
FILE_NAME = "admin-token"


def token_path(paths) -> Path:
    return Path(paths.runtime_dir) / FILE_NAME


def create(paths) -> str:
    """Write a fresh token (0600 file in a 0700 dir, replaced atomically) and return it."""
    d = Path(paths.runtime_dir)
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    token = secrets.token_urlsafe(32)
    tmp = d / f".{FILE_NAME}.{os.getpid()}.tmp"
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, token.encode())
    finally:
        os.close(fd)
    os.replace(tmp, d / FILE_NAME)
    return token


def remove(paths, token: str | None) -> None:
    """Delete the token file at shutdown, but only if it is still ours (a newer daemon may own it)."""
    if not token:
        return
    p = token_path(paths)
    try:
        if p.read_text().strip() == token:
            p.unlink()
    except OSError:
        pass


def _candidates(paths) -> list[Path]:
    out = [token_path(paths)]
    if not getattr(paths, "dev", False):   # a client started without XDG_RUNTIME_DIR
        out.append(Path(f"/run/user/{os.getuid()}") / "chaotic-pixel" / FILE_NAME)
    return out


def read(paths) -> str | None:
    """The running daemon's token for a same-user client (CLI / MCP), or None."""
    for p in _candidates(paths):
        try:
            st = p.stat()
            if st.st_uid != os.getuid():
                continue
            tok = p.read_text().strip()
        except OSError:
            continue
        if tok:
            return tok
    return None


def matches(expected: str | None, given: str | None) -> bool:
    if not expected or not given:
        return False
    return hmac.compare_digest(expected.encode(), given.strip().encode())
