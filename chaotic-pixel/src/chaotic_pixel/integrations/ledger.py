# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""What Chaotic Pixel *created* in files it shares with other programs, so removal is truly reversible.

Removing "our entries" alone is not enough: register on a ``~/.claude.json`` without an
``mcpServers`` key would leave ``"mcpServers": {}`` behind, ``hooks install`` on a missing
``~/.codex/hooks.json`` would leave ``{}``, and the Steam shortcut would leave its grid art.
The ledger (``<state_dir>/created-entries.json``) records, per shared file:

* ``file``: the file did not exist before our first write;
* ``dirs``: parent directories we had to create (removed only when empty);
* ``containers``: JSON key paths (e.g. ``["mcpServers"]``) that did not exist before we added them;
* ``extra``: other files we created next to it (grid art), with the SHA-256 we wrote.

Removal deletes only what the ledger says we created and only while it is still empty /
unchanged, so a container or file that someone else has since put content into is kept.
Without a ledger record nothing extra is deleted (the safe direction).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from ..core.fsutil import read_json, write_json

NAME = "created-entries.json"


def _file(paths) -> Path:
    return paths.state_dir / NAME


def load(paths) -> dict:
    data = read_json(_file(paths), {}) or {}
    return data if isinstance(data, dict) else {}


def _save(paths, data: dict) -> None:
    data = {k: v for k, v in data.items() if v}
    f = _file(paths)
    if data:
        write_json(f, data)
    else:
        try:
            f.unlink()
        except FileNotFoundError:
            pass


def entry(paths, path: Path) -> dict:
    return dict(load(paths).get(str(path)) or {})


def missing_dirs(path: Path) -> list[str]:
    """Parent directories of ``path`` that do not exist yet (outermost first)."""
    out = []
    d = Path(path).parent
    while not d.exists():
        out.append(str(d))
        if d.parent == d:
            break
        d = d.parent
    return list(reversed(out))


def record(paths, path: Path, *, created_file: bool = False, dirs=(), containers=(), extra=None) -> None:
    data = load(paths)
    e = dict(data.get(str(path)) or {})
    if created_file:
        e["file"] = True
    if dirs:
        e["dirs"] = sorted(set(e.get("dirs", [])) | set(dirs))
    if containers:
        have = [list(c) for c in e.get("containers", [])]
        for c in containers:
            if list(c) not in have:
                have.append(list(c))
        e["containers"] = have
    if extra:
        merged = dict(e.get("extra") or {})
        merged.update(extra)
        e["extra"] = merged
    if e:
        data[str(path)] = e
        _save(paths, data)


def update(paths, path: Path, e: dict | None) -> None:
    data = load(paths)
    e = {k: v for k, v in (e or {}).items() if v}
    if e:
        data[str(path)] = e
    else:
        data.pop(str(path), None)
    _save(paths, data)


def drop_empty_containers(doc: dict, containers) -> list[list[str]]:
    """Delete the recorded containers that are now empty (deepest first). Returns the ones deleted."""
    removed = []
    for c in sorted((list(c) for c in containers), key=len, reverse=True):
        cur = doc
        for k in c[:-1]:
            cur = cur.get(k) if isinstance(cur, dict) else None
            if cur is None:
                break
        if isinstance(cur, dict) and c[-1] in cur and cur[c[-1]] in ({}, []):
            del cur[c[-1]]
            removed.append(c)
    return removed


def remove_dirs(dirs) -> list[str]:
    """rmdir the recorded directories that are empty (innermost first)."""
    gone = []
    for d in sorted(dirs, key=len, reverse=True):
        try:
            Path(d).rmdir()
            gone.append(d)
        except FileNotFoundError:
            gone.append(d)
        except OSError:
            pass   # not empty: someone else uses it now
    return gone


def sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None
