"""Prefixed UUIDv7 identifiers (`case_0193...`), canonical lowercase hyphenated form."""

from __future__ import annotations

import re
from typing import Final, Literal

import uuid_utils

from onboardkit_core.constants import DEFAULT_TENANT_ID

Prefix = Literal[
    "ten",
    "case",
    "mrc",
    "evt",
    "tok",
    "msg",
    "dec",
    "pay",
    # M2 review and appeals (schema.sql "M2 review and appeals").
    "rvw",
    "asg",
    "adc",
    "apl",
    "aps",
    "sig",
    "rsm",
]

_UUID7: Final = r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_PATTERNS: Final[dict[str, re.Pattern[str]]] = {
    p: re.compile(rf"^{p}_{_UUID7}$")
    for p in (
        "case", "mrc", "evt", "tok", "msg", "dec", "pay",
        "rvw", "asg", "adc", "apl", "aps", "sig", "rsm",
    )
}  # fmt: skip
_TENANT: Final = re.compile(rf"^ten_(default|{_UUID7})$")


def new_id(prefix: Prefix) -> str:
    """Return a new time-ordered id such as `case_0193a1b2-...`."""
    return f"{prefix}_{uuid_utils.uuid7()}"


def is_valid_id(prefix: Prefix, value: str) -> bool:
    """True when `value` is a well-formed id with `prefix` (the default tenant is valid for
    `ten`)."""
    if prefix == "ten":
        return value == DEFAULT_TENANT_ID or _TENANT.fullmatch(value) is not None
    return _PATTERNS[prefix].fullmatch(value) is not None
