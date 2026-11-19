# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Minimal, text-preserving TOML edits (stdlib only; ``tomllib`` is read-only).

Only what ``register`` needs: find a ``[table]`` header, set/remove ``key = value`` lines
directly under it (before any sub-table), append a table, remove a table and its
sub-tables.  Every caller re-parses the result with ``tomllib`` and compares it with the
input, so a mistake here can never be written silently.
"""
from __future__ import annotations

import json
import re

_HEADER = re.compile(r"^\s*\[(\[)?\s*([^\]]+?)\s*\](\])?\s*(#.*)?$")


def _norm_table(name: str) -> str:
    parts = []
    for part in re.findall(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|[^.\s]+', name):
        if part[0] in "\"'":
            part = part[1:-1]
        parts.append(part)
    return ".".join(parts)


def quote_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def table_header(*parts: str) -> str:
    return "[" + ".".join(quote_key(p) for p in parts) + "]"


def format_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(format_value(v) for v in value) + "]"
    raise TypeError(f"unsupported TOML value {value!r}")


def _headers(lines: list[str]) -> list[tuple[int, str]]:
    out = []
    in_multiline = False
    for index, line in enumerate(lines):
        if line.count('"""') % 2 == 1 or line.count("'''") % 2 == 1:
            in_multiline = not in_multiline
            continue
        if in_multiline:
            continue
        match = _HEADER.match(line)
        if match and not line.lstrip().startswith("#"):
            out.append((index, _norm_table(match.group(2))))
    return out


def table_span(text: str, table: str) -> tuple[int, int] | None:
    """(header line index, index of the next header or len) for ``table``."""
    lines = text.splitlines()
    headers = _headers(lines)
    for pos, (index, name) in enumerate(headers):
        if name == table:
            end = headers[pos + 1][0] if pos + 1 < len(headers) else len(lines)
            return index, end
    return None


def set_keys(text: str, table: str, values: dict) -> str:
    """Set ``key = value`` lines directly under ``[table]`` (created at the end if absent)."""
    lines = text.splitlines()
    span = table_span(text, table)
    if span is None:
        header = "[" + ".".join(quote_key(p) for p in table.split(".")) + "]"
        block = ([""] if lines and lines[-1].strip() else []) + [header]
        block += [f"{quote_key(k)} = {format_value(v)}" for k, v in values.items()]
        return "\n".join(lines + block) + "\n"
    start, end = span
    pending = dict(values)
    for index in range(start + 1, end):
        match = re.match(r"^\s*([A-Za-z0-9_\"'-]+)\s*=", lines[index])
        if match:
            key = match.group(1).strip("\"'")
            if key in pending:
                lines[index] = f"{quote_key(key)} = {format_value(pending.pop(key))}"
    insert = [f"{quote_key(k)} = {format_value(v)}" for k, v in pending.items()]
    lines[start + 1:start + 1] = insert
    return "\n".join(lines) + "\n"


def remove_keys(text: str, table: str, keys: list[str]) -> str:
    span = table_span(text, table)
    if span is None:
        return text
    lines = text.splitlines()
    start, end = span
    keep = []
    for index, line in enumerate(lines):
        if start < index < end:
            match = re.match(r"^\s*([A-Za-z0-9_\"'-]+)\s*=", line)
            if match and match.group(1).strip("\"'") in keys:
                continue
        keep.append(line)
    return "\n".join(keep) + "\n"


def remove_table(text: str, table: str) -> str:
    """Remove ``[table]`` and every ``[table.*]`` sub-table."""
    lines = text.splitlines()
    headers = _headers(lines)
    drop: set[int] = set()
    for pos, (index, name) in enumerate(headers):
        if name == table or name.startswith(table + "."):
            end = headers[pos + 1][0] if pos + 1 < len(headers) else len(lines)
            drop.update(range(index, end))
    kept = [line for i, line in enumerate(lines) if i not in drop]
    while len(kept) >= 2 and not kept[-1].strip() and not kept[-2].strip():
        kept.pop()
    if drop and max(drop) == len(lines) - 1 and kept and not kept[-1].strip():
        # the removed table(s) ended the file: drop the separator line ``set_keys`` added
        # in front of them, so add + remove round-trips byte-for-byte
        kept.pop()
    return "\n".join(kept) + ("\n" if kept else "")
