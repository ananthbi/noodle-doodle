"""The single place providers build `onboardkit_policy.CheckResult` (ids/codes/numbers)."""

from __future__ import annotations

from onboardkit_policy import CheckResult
from onboardkit_policy.models import CheckStatus


def check_result(
    check: str,
    status: CheckStatus,
    *,
    provider: str,
    match_score: float | None = None,
    secondary_attribute_match: bool | None = None,
    error_code: str | None = None,
    reason_code: str | None = None,
) -> CheckResult:
    return CheckResult(
        check=check,
        status=status,
        provider=provider,
        match_score=match_score,
        secondary_attribute_match=secondary_attribute_match,
        error_code=error_code,
        reason_code=reason_code,
    )
