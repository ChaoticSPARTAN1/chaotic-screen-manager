# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""JSON load/dump that keeps the file's own style (indent, trailing newline, key order).

Claude Code and Codex write their JSON files with 2-space indentation and non-ASCII
characters unescaped; dumping the same way makes untouched parts byte-identical.
"""

from __future__ import annotations

import json
import re


def detect_style(raw: bytes | None) -> dict:
    if not raw:
        return {"indent": 2, "newline": True}
    text = raw.decode("utf-8", errors="replace")
    m = re.search(r"\n([ \t]+)\S", text)
    indent: int | str = 2
    if m:
        ws = m.group(1)
        indent = "\t" if ws.startswith("\t") else len(ws)
    elif "\n" not in text.strip():
        indent = None  # single-line file
    return {"indent": indent, "newline": text.endswith("\n")}


def loads(raw: bytes | None) -> dict:
    if raw is None or not raw.strip():
        return {}
    doc = json.loads(raw.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("top level is not a JSON object")
    return doc


def dumps(doc, style: dict) -> bytes:
    text = json.dumps(doc, indent=style["indent"], ensure_ascii=False)
    if style["newline"]:
        text += "\n"
    return text.encode("utf-8")


def json_transform(mutate):
    """Wrap ``mutate(doc) -> None`` into a byte transform for edit_shared_file."""
    def transform(raw: bytes | None) -> bytes | None:
        doc = loads(raw)
        before = json.dumps(doc, sort_keys=True)
        mutate(doc)
        if json.dumps(doc, sort_keys=True) == before:
            return raw
        return dumps(doc, detect_style(raw))
    return transform


def without(doc: dict, path: tuple) -> dict:
    """Deep copy of doc with one nested key removed (for 'everything else unchanged' checks)."""
    out = json.loads(json.dumps(doc))
    cur = out
    for k in path[:-1]:
        cur = cur.get(k, {}) if isinstance(cur, dict) else {}
    if isinstance(cur, dict):
        cur.pop(path[-1], None)
    return out
