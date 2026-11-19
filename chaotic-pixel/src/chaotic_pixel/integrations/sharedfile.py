# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The contract for every edit of a file shared with other programs.

* idempotent: a second run changes no byte;
* merge-safe: only our entries change; foreign content stays byte-identical where we can
  keep the original formatting, and always parses equal;
* ``dry_run`` returns the unified diff and changes nothing;
* a real run writes ``<file>.chaotic-pixel-bak-<UTC>`` first, re-checks mtime/size/SHA-256
  just before the atomic rename (redoing the merge, at most 3 times, if another program
  wrote the file meanwhile), then re-reads the result and runs ``verify``.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..core.fsutil import FileStamp, atomic_write, utc_stamp
from ..core.registry import OpError

Transform = Callable[[bytes | None], bytes | None]   # None result = delete the file
Verify = Callable[[bytes | None, bytes | None], None]  # (old, new) -> raises on problems
Render = Callable[[bytes | None], str]                 # binary file -> readable text for the diff


@dataclass
class EditResult:
    path: str
    changed: bool
    diff: str = ""
    backup: str | None = None
    attempts: int = 0
    notes: list[str] = field(default_factory=list)
    new_sha256: str | None = None   # SHA-256 of the bytes that are (or would be) written; None = delete

    def as_dict(self) -> dict:
        d = {"path": self.path, "changed": self.changed, "diff": self.diff, "backup": self.backup,
             "attempts": self.attempts, "notes": self.notes}
        if self.changed:
            d["new_sha256"] = self.new_sha256
        return d


def unified_diff(path: Path, old: bytes | None, new: bytes | None, render: Render | None = None) -> str:
    if render:
        a = render(old).splitlines(keepends=True)
        b = render(new).splitlines(keepends=True)
    else:
        a = (old or b"").decode(errors="replace").splitlines(keepends=True)
        b = (new or b"").decode(errors="replace").splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, f"{path} (current)", f"{path} (after)"))


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def edit_shared_file(path: Path, transform: Transform, verify: Verify | None = None, dry_run: bool = False,
                     max_attempts: int = 3, before_rename: Callable[[], None] | None = None,
                     render: Render | None = None, backup_on_delete: bool = True) -> EditResult:
    path = Path(path)
    for attempt in range(1, max_attempts + 1):
        stamp = FileStamp.of(path)
        old = _read(path)
        new = transform(old)
        if new == old:
            return EditResult(str(path), False, attempts=attempt, notes=["already up to date"])
        diff = unified_diff(path, old, new, render)
        sha = hashlib.sha256(new).hexdigest() if new is not None else None
        if dry_run:
            return EditResult(str(path), True, diff, attempts=attempt, notes=["dry run: nothing written"],
                              new_sha256=sha)
        if verify:
            verify(old, new)   # verify the planned content before touching anything
        backup = None
        if old is not None and (new is not None or backup_on_delete):
            backup = f"{path}.chaotic-pixel-bak-{utc_stamp()}"
            shutil.copy2(path, backup)
        if before_rename:
            before_rename()    # test hook: simulate a concurrent writer
        if FileStamp.of(path) != stamp:
            if backup:
                os.unlink(backup)
            continue           # someone else wrote the file: redo the merge on the new content
        if new is None:
            path.unlink()
        else:
            atomic_write(path, new)
        written = _read(path)
        if written != new:
            raise OpError("verify_failed", f"{path} changed right after our write; backup kept at {backup}")
        if verify:
            verify(old, written)
        return EditResult(str(path), True, diff, backup, attempt, new_sha256=sha)
    raise OpError("concurrent_writer", f"{path} kept changing while we merged ({max_attempts} attempts); nothing "
                                       "written", hint="close the program that is writing it and retry")
