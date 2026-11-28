"""Hash-chained `reveal_audit`: the core audit-log algorithm (docs/architecture/data-model.md):

    entry     = every reveal_audit column except prev_hash and hash
                (timestamps RFC 3339 UTC with microseconds and `Z`)
    hash      = SHA-256( prev_hash || JCS(entry) )
    prev_hash = previous row's hash; 32 zero bytes for seq = 1

Entries hold ids, codes and the purpose only: never plaintext or ciphertext.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

Operation = Literal["reveal", "forward", "shred_subject", "shred_tenant"]
Outcome = Literal["allowed", "denied", "shredded", "not_found"]
ZERO_HASH = bytes(32)


def rfc3339(ts: datetime) -> str:
    if ts.tzinfo is None:
        raise ValueError("audit timestamps must be timezone-aware")
    return ts.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def canonical_json(obj: Mapping[str, object]) -> bytes:
    """RFC 8785 JCS for flat objects of ASCII keys with string/int/null values (all we hash).

    For this value domain JCS reduces to: keys sorted, no insignificant whitespace, minimal string
    escaping, integers in shortest form. Floats are rejected (JCS number formatting differs).
    """
    for value in obj.values():
        if isinstance(value, float | bool) or not isinstance(value, str | int | None):
            raise TypeError("canonical_json only accepts str/int/None values")
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


@dataclass(frozen=True)
class RevealAuditEntry:
    tenant_id: str
    seq: int
    occurred_at: datetime
    operation: Operation
    purpose: str
    caller_service: str
    outcome: Outcome
    token: str | None = None
    subject_id: str | None = None
    field: str | None = None
    vendor: str | None = None

    def canonical_fields(self) -> dict[str, str | int | None]:
        return {
            "tenant_id": self.tenant_id,
            "seq": self.seq,
            "occurred_at": rfc3339(self.occurred_at),
            "operation": self.operation,
            "token": self.token,
            "subject_id": self.subject_id,
            "field": self.field,
            "purpose": self.purpose,
            "vendor": self.vendor,
            "caller_service": self.caller_service,
            "outcome": self.outcome,
        }

    def chain_hash(self, prev_hash: bytes) -> bytes:
        if len(prev_hash) != 32:
            raise ValueError("prev_hash must be 32 bytes")
        return hashlib.sha256(prev_hash + canonical_json(self.canonical_fields())).digest()
