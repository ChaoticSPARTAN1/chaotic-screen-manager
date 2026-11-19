# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""A small JSON-Schema subset: type, properties, required, enum, minimum, maximum,
minLength, maxLength, maxItems, items, default, additionalProperties.

``validate`` returns a new value with defaults filled in and raises SchemaError
with a JSON-pointer-ish path on the first problem.
"""

from __future__ import annotations

import copy

_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool,
    "integer": int, "number": (int, float), "null": type(None),
}


class SchemaError(ValueError):
    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path or '/'}: {message}")
        self.path = path
        self.detail = message


def _type_ok(t, value) -> bool:
    if isinstance(t, list):
        return any(_type_ok(x, value) for x in t)
    if t in ("integer", "number") and isinstance(value, bool):
        return False
    if t == "integer" and isinstance(value, float) and value.is_integer():
        return True
    return isinstance(value, _TYPES[t])


def validate(schema: dict, value, path: str = ""):
    if not schema:
        return value
    t = schema.get("type")
    if t is not None and not _type_ok(t, value):
        raise SchemaError(path, f"expected {t}, got {type(value).__name__}")
    if t == "integer" and isinstance(value, float):
        value = int(value)
    if "enum" in schema and value not in schema["enum"]:
        raise SchemaError(path, f"must be one of {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise SchemaError(path, f"must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise SchemaError(path, f"must be <= {schema['maximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise SchemaError(path, f"must have at least {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise SchemaError(path, f"must have at most {schema['maxLength']} characters")
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise SchemaError(path, f"at most {schema['maxItems']} items")
        if "items" in schema:
            value = [validate(schema["items"], v, f"{path}/{i}") for i, v in enumerate(value)]
    if isinstance(value, dict) and (t == "object" or "properties" in schema):
        props = schema.get("properties", {})
        out = dict(value)
        for key in schema.get("required", []):
            if key not in out:
                raise SchemaError(f"{path}/{key}", "is required")
        extra = schema.get("additionalProperties", True)
        for key in list(out):
            if key in props:
                out[key] = validate(props[key], out[key], f"{path}/{key}")
            elif extra is False:
                raise SchemaError(f"{path}/{key}", "unknown parameter")
            elif isinstance(extra, dict):
                out[key] = validate(extra, out[key], f"{path}/{key}")
        for key, sub in props.items():
            if key not in out and "default" in sub:
                out[key] = copy.deepcopy(sub["default"])
        return out
    return value


# ---- tiny builders so op definitions stay readable ------------------------------------
def obj(props: dict | None = None, required: list[str] | None = None, extra: bool | dict = False, **kw) -> dict:
    s = {"type": "object", "properties": props or {}, "additionalProperties": extra}
    if required:
        s["required"] = required
    s.update(kw)
    return s


def s_str(desc: str = "", **kw) -> dict:
    return {"type": "string", "description": desc, **kw}


def s_int(desc: str = "", **kw) -> dict:
    return {"type": "integer", "description": desc, **kw}


def s_num(desc: str = "", **kw) -> dict:
    return {"type": "number", "description": desc, **kw}


def s_bool(desc: str = "", **kw) -> dict:
    return {"type": "boolean", "description": desc, **kw}


def s_enum(values, desc: str = "", **kw) -> dict:
    return {"type": "string", "enum": list(values), "description": desc, **kw}


def s_arr(items: dict, desc: str = "", **kw) -> dict:
    return {"type": "array", "items": items, "description": desc, **kw}


def s_obj(desc: str = "", **kw) -> dict:
    return {"type": "object", "description": desc, **kw}


CONFIRM = {"type": "boolean", "description": "Must be true: this operation changes something outside the panel or is hard to undo."}
DRY_RUN = {"type": "boolean", "default": False, "description": "Print the diff and the commands; change nothing."}
