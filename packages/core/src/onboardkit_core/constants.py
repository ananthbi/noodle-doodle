"""Shared names that more than one service must agree on (api <-> worker <-> web).

Changing any value here is an interface change: add a note in docs/plan/coordination.md first.
"""

from __future__ import annotations

from typing import Final

# ---------------------------------------------------------------- tenancy
DEFAULT_TENANT_ID: Final = "ten_default"

# ---------------------------------------------------------------- DBOS workflow wiring (ADR-0005)
#: Registered name of the per-case workflow function in onboardkit_worker.
ONBOARDING_WORKFLOW: Final = "onboarding_workflow"
#: DBOS queue the api enqueues onto. The worker must declare `Queue(ONBOARDING_QUEUE)`.
ONBOARDING_QUEUE: Final = "onboarding"
#: DBOS application name shared by api (client) and worker.
DBOS_APP_NAME: Final = "onboardkit"

# Topics for DBOS send/recv. Payloads carry ids, codes and numbers only (never message text).
#: payload: {"message_id": "msg_..."}
TOPIC_MERCHANT_MESSAGE: Final = "merchant.message"
#: payload: {"profile_revision": int, "edited_fields": [str, ...]}
TOPIC_MERCHANT_CONFIRMED: Final = "merchant.confirmed"
#: payload: {"provider", "order_id", "vendor_event_id", "amount_minor": int|None, "currency":
#: str|None}
TOPIC_PAYMENT_COMPLETED: Final = "payment.completed"
#: payload: {"provider", "inquiry_id", "vendor_event_id", "event_name", "status": str|None}
TOPIC_KYC_UPDATED: Final = "kyc.updated"
#: Sent by the api after it committed an analyst decision on a T3 case (M2).
#: payload: {"decision_id": "dec_...", "outcome": "approve"|"decline", "review_item_id": "rvw_..."}
TOPIC_REVIEW_DECIDED: Final = "review.decided"
#: Sent by the api after it committed an appeal decision (M2).
#: payload: {"decision_id": "dec_...", "outcome": "upheld"|"overturned", "appeal_id": "apl_..."}
TOPIC_APPEAL_DECIDED: Final = "appeal.decided"


def workflow_id_for_case(case_id: str) -> str:
    """The DBOS workflow id of a case's onboarding workflow (also stored in cases.workflow_id).

    Using a deterministic id makes enqueue idempotent: re-enqueueing returns the existing workflow.
    """
    return f"onboarding:{case_id}"


# ---------------------------------------------------------------- case events / Redis
def case_channel(case_id: str) -> str:
    """Redis pub/sub channel for live case events. Messages are `{"case_id": ..., "seq": ...}`."""
    return f"case:{case_id}"


# ---------------------------------------------------------------- JWT audiences / issuers
SESSION_JWT_ISSUER: Final = "onboardkit-api"
SESSION_JWT_AUDIENCE: Final = "onboardkit-merchant"
SESSION_TTL_SECONDS: Final = 24 * 3600
INTERNAL_TOKEN_TTL_SECONDS: Final = 60

# ---------------------------------------------------------------- roles (ADR-0010)
ROLE_MERCHANT: Final = "merchant"
ROLE_PLATFORM_ADMIN: Final = "platform_admin"
#: Tenant-scoped staff roles (M2 reviewer surface). `senior_analyst` includes every `analyst` right.
ROLE_ANALYST: Final = "analyst"
ROLE_SENIOR_ANALYST: Final = "senior_analyst"
