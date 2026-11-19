# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Valve KeyValues: text VDF (``.acf``, ``libraryfolders.vdf``, ``localconfig.vdf``) and
binary VDF (``shortcuts.vdf``).

The binary codec keeps type tags and key order so ``dumps_binary(loads_binary(b)) == b``
for every file Steam writes; ``tools/steam_shortcut.py`` refuses to edit a file for which
that round trip fails.
"""

from __future__ import annotations

import struct

# ---------------------------------------------------------------------------- text
_ESC = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


def _tokens(text: str):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif c in "{}":
            yield c
            i += 1
        elif c == '"':
            i += 1
            buf = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    buf.append(_ESC.get(text[i + 1], text[i + 1]))
                    i += 2
                else:
                    buf.append(text[i])
                    i += 1
            i += 1
            yield ("s", "".join(buf))
        else:
            j = i
            while j < n and text[j] not in " \t\r\n{}\"":
                j += 1
            yield ("s", text[i:j])
            i = j


def loads_text(text: str) -> dict:
    """Parse text KeyValues into nested dicts (later duplicate keys win)."""
    root: dict = {}
    stack = [root]
    key = None
    for tok in _tokens(text):
        if tok == "{":
            if key is None:
                raise ValueError("'{' without key")
            child: dict = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif tok == "}":
            if len(stack) == 1:
                raise ValueError("unbalanced '}'")
            stack.pop()
        else:
            if key is None:
                key = tok[1]
            else:
                stack[-1][key] = tok[1]
                key = None
    return root


def get_ci(d: dict, *path: str, default=None):
    """Case-insensitive nested lookup (Steam is inconsistent about key case)."""
    cur = d
    for key in path:
        if not isinstance(cur, dict):
            return default
        low = key.lower()
        for k, v in cur.items():
            if k.lower() == low:
                cur = v
                break
        else:
            return default
    return cur


# ---------------------------------------------------------------------------- binary
T_MAP, T_STR, T_INT32, T_FLOAT, T_PTR, T_WSTR, T_COLOR, T_UINT64, T_END = 0, 1, 2, 3, 4, 5, 6, 7, 8
T_INT64 = 10


class BinNode(list):
    """Ordered list of (type, key, value). Maps hold BinNode values."""

    def get(self, key, default=None):
        for t, k, v in self:
            if k == key:
                return v
        return default

    def set(self, key, value, t=None) -> None:
        for i, (tt, k, _v) in enumerate(self):
            if k == key:
                self[i] = (t if t is not None else tt, k, value)
                return
        if t is None:
            t = T_MAP if isinstance(value, BinNode) else T_INT32 if isinstance(value, int) else T_STR
        self.append((t, key, value))

    def remove(self, key) -> bool:
        for i, (_t, k, _v) in enumerate(self):
            if k == key:
                del self[i]
                return True
        return False


def _cstr(data: bytes, pos: int) -> tuple[str, int]:
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("utf-8", errors="surrogateescape"), end + 1


def _parse(data: bytes, pos: int) -> tuple[BinNode, int]:
    node = BinNode()
    while True:
        t = data[pos]
        pos += 1
        if t == T_END:
            return node, pos
        key, pos = _cstr(data, pos)
        if t == T_MAP:
            val, pos = _parse(data, pos)
        elif t in (T_STR,):
            val, pos = _cstr(data, pos)
        elif t in (T_INT32, T_PTR, T_COLOR):
            val = struct.unpack_from("<i" if t == T_INT32 else "<I", data, pos)[0]
            pos += 4
        elif t == T_FLOAT:
            val = struct.unpack_from("<f", data, pos)[0]
            pos += 4
        elif t == T_UINT64:
            val = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        elif t == T_INT64:
            val = struct.unpack_from("<q", data, pos)[0]
            pos += 8
        else:
            raise ValueError(f"unsupported binary VDF type {t} at {pos}")
        node.append((t, key, val))


def loads_binary(data: bytes) -> BinNode:
    node, pos = _parse(data, 0)
    if pos != len(data):
        # Steam writes a trailing T_END for the root; anything else is unexpected
        if data[pos:] != b"\x08":
            raise ValueError(f"{len(data) - pos} trailing bytes")
        node.append((T_END, "__trailing_end__", None))
    return node


def _enc(s: str) -> bytes:
    return s.encode("utf-8", errors="surrogateescape") + b"\x00"


def dumps_binary(node: BinNode) -> bytes:
    out = bytearray()
    trailing = False
    for t, k, v in node:
        if k == "__trailing_end__":
            trailing = True
            continue
        out.append(t)
        out += _enc(k)
        if t == T_MAP:
            out += dumps_binary(v)
        elif t == T_STR:
            out += _enc(v)
        elif t == T_INT32:
            out += struct.pack("<i", v)
        elif t in (T_PTR, T_COLOR):
            out += struct.pack("<I", v)
        elif t == T_FLOAT:
            out += struct.pack("<f", v)
        elif t == T_UINT64:
            out += struct.pack("<Q", v)
        elif t == T_INT64:
            out += struct.pack("<q", v)
    out.append(T_END)
    if trailing:
        out.append(T_END)
    return bytes(out)


def render_text(node: BinNode | None, prefix: str = "") -> str:
    """Readable one-line-per-field rendering of a binary VDF tree (for dry-run diffs)."""
    if node is None:
        return ""
    lines = []
    for t, k, v in node:
        if k == "__trailing_end__":
            continue
        path = f"{prefix}{k}"
        if t == T_MAP:
            lines.append(f"{path}/\n")
            lines.append(render_text(v, path + "/"))
        elif t == T_STR:
            lines.append(f"{path} = {v!r}\n")
        else:
            lines.append(f"{path} = {v}\n")
    return "".join(lines)


def render_binary_bytes(raw: bytes | None) -> str:
    if raw is None:
        return ""
    try:
        return render_text(loads_binary(raw))
    except (ValueError, IndexError, struct.error) as exc:
        return f"<unparseable binary VDF, {len(raw)} bytes: {exc}>\n"
