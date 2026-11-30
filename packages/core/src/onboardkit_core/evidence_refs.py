"""The `evidence_ref` scheme of the analyst evidence pack (OpenAPI `EvidenceRef`, FR-4.2).

One definition for both sides of a reviewer-summary citation: the api builds the evidence pack with
these refs and drops summary claims whose citations do not resolve to one of them; the worker builds
the summary agent's evidence with the same refs, so the claims it stores resolve. Pure functions.
"""

from __future__ import annotations

from typing import Final

#: The merchant-confirmed profile (one per case).
PROFILE_REF: Final = "profile:confirmed"
#: The pinned policy bundle (one per case).
POLICY_REF: Final = "policy:bundle"


def check_ref(check: str) -> str:
    return f"check:{check}"


def signal_ref(signal_id: str) -> str:
    return f"signal:{signal_id}"


def risk_ref(decision_id: str) -> str:
    """The risk breakdown of the policy-engine decision `decision_id`."""
    return f"risk:{decision_id}"


def decision_ref(decision_id: str) -> str:
    return f"decision:{decision_id}"


def audit_ref(seq: int) -> str:
    return f"audit:{seq}"


def appeal_statement_ref(statement_id: str) -> str:
    return f"appeal:{statement_id}"
