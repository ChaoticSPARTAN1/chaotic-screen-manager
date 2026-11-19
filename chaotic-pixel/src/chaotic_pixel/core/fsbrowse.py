# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Read-only folder listing for the controller-navigable import browser."""

from __future__ import annotations

import os
from pathlib import Path

from .assets import IMPORTABLE, PREVIEW_ONLY
from .registry import OpError

IMAGE_EXTS = IMPORTABLE | PREVIEW_ONLY


def allowed_roots(home: Path) -> list[Path]:
    return [home, Path("/run/media"), Path("/tmp")]


def quick_roots(home: Path) -> list[dict]:
    roots = [{"label": "Home", "path": str(home)}]
    for sub in ("Pictures", "Downloads", "Desktop"):
        if (home / sub).is_dir():
            roots.append({"label": sub, "path": str(home / sub)})
    media = Path("/run/media")
    try:
        for user in media.iterdir():
            for card in sorted(user.iterdir()):
                if card.is_dir():
                    roots.append({"label": card.name, "path": str(card)})
    except OSError:
        pass
    return roots


def browse(path: str | None, home: Path, images_only: bool = True, confirm: bool = False,
           show_hidden: bool = False) -> dict:
    p = Path(path or home).expanduser()
    if not p.is_absolute():
        raise OpError("invalid_path", "path must be absolute")
    real = Path(os.path.realpath(p))
    if not confirm and not any(real == r or r in real.parents for r in map(lambda x: Path(os.path.realpath(x)),
                                                                           allowed_roots(home))):
        raise OpError("outside_roots", f"{real} is outside $HOME, /run/media and /tmp",
                      hint="pass confirm: true to browse it anyway")
    if not real.is_dir():
        raise OpError("not_a_directory", f"{real} is not a directory")
    dirs, files = [], []
    try:
        entries = sorted(os.scandir(real), key=lambda e: e.name.lower())
    except OSError as exc:
        raise OpError("unreadable", str(exc)) from None
    for e in entries:
        if not show_hidden and e.name.startswith("."):
            continue
        try:
            st = e.stat()
        except OSError:
            continue
        if e.is_dir():
            dirs.append({"name": e.name, "path": e.path, "type": "dir", "mtime": st.st_mtime})
            continue
        ext = os.path.splitext(e.name)[1].lower()
        if images_only and ext not in IMAGE_EXTS:
            continue
        files.append({"name": e.name, "path": e.path, "type": "file", "size": st.st_size, "mtime": st.st_mtime,
                      "importable": ext in IMPORTABLE})
    parent = str(real.parent) if real.parent != real else None
    return {"path": str(real), "parent": parent, "dirs": dirs, "files": files, "roots": quick_roots(home)}
