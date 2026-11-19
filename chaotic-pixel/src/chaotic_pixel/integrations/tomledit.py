# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Line-level TOML edits verified with ``tomllib`` (no third-party TOML writer exists here).

Operations (each re-parses the result and checks that nothing but our part changed):
* ``insert_table``: add a whole ``[table]`` block before the first ``[projects`` header (or at
  the end). Tables are self-delimiting, so this never captures foreign keys.
* ``insert_under_header``: add key lines directly under an existing ``[table]`` header.
* ``remove_table``: remove a table and its sub-tables (``[a]``, ``[a.b]``...).
* ``insert_top_level``: add a top-level key before the first table header (later: notify).
"""

from __future__ import annotations

import copy
import re
import tomllib

HEADER_RE = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


class TomlEditError(ValueError):
    pass


def parse(text: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise TomlEditError(f"TOML does not parse: {exc}") from None


def _header_name(line: str) -> str | None:
    m = HEADER_RE.match(line)
    return m.group(1).replace(" ", "") if m else None


def _split_key(name: str) -> list[str]:
    parts, cur, q = [], "", None
    for ch in name:
        if q:
            if ch == q:
                q = None
            else:
                cur += ch
        elif ch in "\"'":
            q = ch
        elif ch == ".":
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def _get(doc: dict, keys: list[str]):
    cur = doc
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


def _without(doc: dict, keys: list[str], reference: dict | None = None) -> dict:
    """Copy of doc without ``keys``; parent tables left empty are dropped unless ``reference`` has them."""
    out = copy.deepcopy(doc)
    parent = _get(out, keys[:-1]) if len(keys) > 1 else out
    if isinstance(parent, dict):
        parent.pop(keys[-1], None)
    for depth in range(len(keys) - 1, 0, -1):
        node = _get(out, keys[:depth])
        if isinstance(node, dict) and not node and (reference is None or _get(reference, keys[:depth]) is None):
            holder = _get(out, keys[: depth - 1]) if depth > 1 else out
            holder.pop(keys[depth - 1], None)
    return out


def has_table(text: str, dotted: str) -> bool:
    return _get(parse(text), _split_key(dotted)) is not None


def insert_table(text: str, dotted: str, body_lines: list[str], extra_tables: dict[str, list[str]] | None = None) -> str:
    """Insert ``[dotted]`` + body (and optional sub-tables) as one block."""
    before = parse(text)
    if _get(before, _split_key(dotted)) is not None:
        raise TomlEditError(f"[{dotted}] already exists")
    block = [f"[{dotted}]"] + body_lines
    for sub, lines in (extra_tables or {}).items():
        block += ["", f"[{dotted}.{sub}]"] + lines
    lines = text.splitlines(keepends=True)
    idx = next((i for i, l in enumerate(lines) if (_header_name(l) or "").startswith("projects")), None)
    chunk = "\n".join(block) + "\n"
    if idx is None:
        prefix = text if text.endswith("\n") or not text else text + "\n"
        new = prefix + ("\n" if prefix.strip() else "") + chunk
    else:
        new = "".join(lines[:idx]) + chunk + "\n" + "".join(lines[idx:])
    after = parse(new)
    if _without(after, _split_key(dotted), before) != before:
        raise TomlEditError("insert changed foreign content; refusing")
    return new


def insert_under_header(text: str, dotted: str, key_lines: list[str]) -> str:
    before = parse(text)
    lines = text.splitlines(keepends=True)
    idx = next((i for i, l in enumerate(lines) if _header_name(l) == dotted.replace(" ", "")), None)
    if idx is None:
        raise TomlEditError(f"[{dotted}] not found")
    new = "".join(lines[: idx + 1]) + "".join(l + "\n" for l in key_lines) + "".join(lines[idx + 1:])
    after = parse(new)
    keys = _split_key(dotted)
    a, b = _get(after, keys), _get(before, keys)
    added = {k for k in a if k not in b}
    if {k: v for k, v in a.items() if k not in added} != b:
        raise TomlEditError("insert changed existing keys of the table")
    rest_after, rest_before = _without(after, keys, before), _without(before, keys, before)
    if rest_after != rest_before:
        raise TomlEditError("insert changed foreign content")
    return new


def remove_table(text: str, dotted: str) -> str:
    """Remove ``[dotted]`` and its sub-tables. Blank-line handling mirrors ``insert_table`` so that
    insert + remove restores the original bytes: the blank lines *before* our header belong to the
    preceding content and are kept when another table follows; the blank separator *after* our block
    (added by the insert) goes with it; at end of file the blank before our block is dropped (the
    insert added it there)."""
    keys = _split_key(dotted)
    before = parse(text)
    if _get(before, keys) is None:
        return text
    norm = dotted.replace(" ", "")
    out, skipping = [], False
    pending_blank: list[str] = []
    held_blank: list[str] = []   # blanks seen just before our header
    for line in text.splitlines(keepends=True):
        name = _header_name(line)
        if name is not None:
            ours = name == norm or name.startswith(norm + ".")
            if ours:
                if not skipping:
                    held_blank = pending_blank
                pending_blank = []
                skipping = True
                continue
            if skipping:
                out += held_blank      # blanks inside/after our block are dropped
                held_blank = []
            else:
                out += pending_blank
            pending_blank = []
            skipping = False
        if skipping:
            continue
        if not line.strip():
            pending_blank.append(line)
            continue
        out += pending_blank
        pending_blank = []
        out.append(line)
    if not skipping:
        out += pending_blank
    new = "".join(out)
    if parse(new) != _without(before, keys):
        raise TomlEditError("removal changed foreign content; refusing")
    return new


def insert_top_level(text: str, key_line: str) -> str:
    before = parse(text)
    lines = text.splitlines(keepends=True)
    idx = next((i for i, l in enumerate(lines) if _header_name(l) is not None), len(lines))
    new = "".join(lines[:idx]) + key_line + "\n" + ("\n" if idx < len(lines) else "") + "".join(lines[idx:])
    after = parse(new)
    key = key_line.split("=", 1)[0].strip()
    if {k: v for k, v in after.items() if k != key} != before or key not in after:
        raise TomlEditError("top-level insert did not land at top level")
    return new


def toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
