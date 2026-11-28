"""RFC 8785 JSON Canonicalization Scheme (JCS) for the value types the audit chain uses.

Supported: dict (str keys), list/tuple, str, int, bool, None and finite floats. Keys are
sorted by their UTF-16 code units, strings are emitted with minimal escaping, and numbers use the
ECMAScript form (integral floats print without a fraction). Floats in audit details are
discouraged; prefer integers or strings.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence


class CanonicalizationError(ValueError):
    pass


def _utf16_key(key: str) -> bytes:
    return key.encode("utf-16-be")


def _number(value: float) -> str:
    if not math.isfinite(value):
        raise CanonicalizationError("non-finite number")
    if value == 0:
        return "0"
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    text = repr(value)
    if "e" in text:
        mantissa, exp = text.split("e")
        sign = "-" if exp.startswith("-") else "+"
        return f"{mantissa}e{sign}{exp.lstrip('+-').lstrip('0') or '0'}"
    return text


def _emit(value: object, out: list[str]) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, int):
        out.append(str(value))
    elif isinstance(value, float):
        out.append(_number(value))
    elif isinstance(value, str):
        out.append(json.dumps(value, ensure_ascii=False))
    elif isinstance(value, Mapping):
        out.append("{")
        items = sorted(value.items(), key=lambda kv: _utf16_key(_key(kv[0])))
        for i, (k, v) in enumerate(items):
            if i:
                out.append(",")
            out.append(json.dumps(_key(k), ensure_ascii=False))
            out.append(":")
            _emit(v, out)
        out.append("}")
    elif isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        out.append("[")
        for i, v in enumerate(value):
            if i:
                out.append(",")
            _emit(v, out)
        out.append("]")
    else:
        raise CanonicalizationError(f"unsupported type {type(value).__name__}")


def _key(key: object) -> str:
    if not isinstance(key, str):
        raise CanonicalizationError("object keys must be strings")
    return key


def canonicalize(value: object) -> bytes:
    """Return the JCS UTF-8 bytes of `value`."""
    out: list[str] = []
    _emit(value, out)
    return "".join(out).encode("utf-8")
