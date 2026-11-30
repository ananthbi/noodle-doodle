"""RFC 9457 problem details with stable codes (openapi.yaml `Problem`, `ProblemCode`).

Responses never contain stack traces, SQL, vendor payloads or request values: `detail` is a fixed
string per call site and validation errors carry only a JSON pointer and a generic message.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from opentelemetry import trace
from starlette.responses import JSONResponse

PROBLEM_BASE: Final = "https://onboardkit.example/problems/"
PROBLEM_MEDIA_TYPE: Final = "application/problem+json"

ProblemCode = Literal[
    "malformed_request",
    "validation_failed",
    "unauthenticated",
    "forbidden",
    "not_found",
    "idempotency_key_missing",
    "idempotency_key_reused",
    "idempotency_request_in_progress",
    "session_already_issued",
    "case_state_conflict",
    "profile_revision_conflict",
    "tenant_slug_taken",
    "payload_too_large",
    "unsupported_media_type",
    "rate_limited",
    "webhook_signature_invalid",
    "webhook_vendor_unknown",
    "dependency_unavailable",
    "internal_error",
    "claim_required",
    "review_item_not_open",
    "review_assignment_conflict",
    "decision_outside_policy",
    "pinned_bundle_unavailable",
    "four_eyes_conflict",
    "appeal_not_available",
    "appeal_closed",
    "appeal_statement_limit_reached",
]

_DEFAULTS: Final[dict[str, tuple[int, str]]] = {
    "malformed_request": (400, "Malformed request"),
    "validation_failed": (422, "Request body failed validation"),
    "unauthenticated": (401, "Authentication required"),
    "forbidden": (403, "Not allowed"),
    "not_found": (404, "Not found"),
    "idempotency_key_missing": (400, "Idempotency-Key header is required"),
    "idempotency_key_reused": (422, "Idempotency-Key was reused with a different request"),
    "idempotency_request_in_progress": (409, "A request with this Idempotency-Key is in progress"),
    "session_already_issued": (
        409,
        "A session token was already issued for this Idempotency-Key; retry with a new key",
    ),
    "case_state_conflict": (409, "The case is not in a state that allows this operation"),
    "profile_revision_conflict": (409, "The profile revision is not the current draft"),
    "tenant_slug_taken": (409, "Tenant slug is already taken"),
    "payload_too_large": (413, "Request body is too large"),
    "unsupported_media_type": (415, "Content-Type must be application/json"),
    "rate_limited": (429, "Rate limit exceeded"),
    "webhook_signature_invalid": (401, "Webhook signature is invalid"),
    "webhook_vendor_unknown": (404, "Unknown webhook vendor"),
    "dependency_unavailable": (503, "A dependency is unavailable"),
    "internal_error": (500, "Internal error"),
    "claim_required": (403, "Claim your application before this step"),
    "review_item_not_open": (409, "The review item is not open on this case"),
    "review_assignment_conflict": (409, "The review item's assignment does not match"),
    "decision_outside_policy": (422, "The decision is outside what the pinned policy allows"),
    "pinned_bundle_unavailable": (409, "The case's pinned policy bundle is unavailable"),
    "four_eyes_conflict": (409, "A second, different analyst must confirm this decision"),
    "appeal_not_available": (409, "There is no appeal on this case"),
    "appeal_closed": (409, "The appeal has been decided"),
    "appeal_statement_limit_reached": (409, "The appeal already has the maximum statements"),
}


@dataclass(frozen=True, slots=True)
class FieldError:
    pointer: str
    detail: str


@dataclass(eq=False)
class ProblemError(Exception):
    """Raise anywhere in a request to return a problem response."""

    code: ProblemCode
    detail: str | None = None
    status: int | None = None
    errors: Sequence[FieldError] = field(default_factory=tuple)
    headers: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__init__(self.code)

    @property
    def status_code(self) -> int:
        return self.status if self.status is not None else _DEFAULTS[self.code][0]


def _trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def problem_body(
    code: ProblemCode,
    *,
    status: int | None = None,
    detail: str | None = None,
    instance: str | None = None,
    errors: Sequence[FieldError] = (),
) -> dict[str, object]:
    default_status, title = _DEFAULTS[code]
    body: dict[str, object] = {
        "type": f"{PROBLEM_BASE}{code}",
        "title": title,
        "status": status if status is not None else default_status,
        "code": code,
    }
    if detail:
        body["detail"] = detail[:1000]
    if instance:
        body["instance"] = instance
    trace_id = _trace_id()
    if trace_id:
        body["trace_id"] = trace_id
    if errors:
        body["errors"] = [
            {"pointer": e.pointer[:200], "detail": e.detail[:300]} for e in errors[:50]
        ]
    return body


def problem_response(
    code: ProblemCode,
    *,
    status: int | None = None,
    detail: str | None = None,
    instance: str | None = None,
    errors: Sequence[FieldError] = (),
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body = problem_body(code, status=status, detail=detail, instance=instance, errors=errors)
    status_code = body["status"]
    assert isinstance(status_code, int)  # noqa: S101 - narrowing only
    return JSONResponse(
        body,
        status_code=status_code,
        media_type=PROBLEM_MEDIA_TYPE,
        headers={"Cache-Control": "no-store", **(headers or {})},
    )


def from_error(exc: ProblemError, instance: str | None = None) -> JSONResponse:
    return problem_response(
        exc.code,
        status=exc.status,
        detail=exc.detail,
        instance=instance,
        errors=exc.errors,
        headers=exc.headers,
    )


def pydantic_pointer(loc: Sequence[int | str]) -> str:
    """Convert a pydantic error location to an RFC 6901 JSON pointer into the body."""
    parts = [str(p).replace("~", "~0").replace("/", "~1") for p in loc if p != "body"]
    return "/" + "/".join(parts) if parts else ""
