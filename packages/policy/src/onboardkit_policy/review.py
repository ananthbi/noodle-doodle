"""What an analyst may decide on a reviewed case, from its pinned bundle (ADR-0001, ADR-0002).
Pure.

An analyst approval is always T2 and may only tighten what the pinned bundle allows: the monthly
limit is at most the pinned T2 limit for the case, the pinned ``post_review_conditions`` always
apply, and extra conditions come only from the pinned ``tier2_conditions``. Reason codes come from
the pinned ``review.reason_codes``. The api enforces these bounds (422 ``decision_outside_policy``)
and shows the same options in the evidence pack, so the two cannot drift.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from .bundle import Bundle
from .errors import PolicyError
from .models import Condition, EffectivePolicy, Frozen, Money
from .packs import ReviewReasonCodes

ReasonKind = Literal["approve", "decline", "appeal_uphold", "appeal_overturn"]


class ReviewOptions(Frozen):
    max_monthly_limit: Money
    mandatory_conditions: tuple[Condition, ...]
    optional_conditions: tuple[Condition, ...]
    reason_codes: ReviewReasonCodes
    four_eyes_required_for_decline: bool
    max_appeal_statements: int


@dataclass(frozen=True, slots=True)
class Violation:
    """A request field outside the pinned bounds (JSON pointer into the request body)."""

    pointer: str
    detail: str


@dataclass(frozen=True, slots=True)
class ApprovedTerms:
    monthly_limit: Money
    conditions: tuple[Condition, ...]


class DecisionOutsidePolicyError(PolicyError):
    def __init__(self, violations: Sequence[Violation]) -> None:
        super().__init__("analyst decision outside the pinned policy")
        self.violations = tuple(violations)


def review_options(bundle: Bundle, eff: EffectivePolicy) -> ReviewOptions:
    """Raises ``PolicyError`` when the pinned bundle predates review settings (fail closed)."""
    pol = bundle.policy
    if pol.review is None:
        raise PolicyError("pinned bundle has no review settings")
    mandatory = pol.post_review_conditions
    taken = {c.code for c in mandatory}
    return ReviewOptions(
        max_monthly_limit=Money(amount_minor=eff.limits.tier2_monthly, currency=eff.currency),
        mandatory_conditions=mandatory,
        optional_conditions=tuple(c for c in pol.tier2_conditions if c.code not in taken),
        reason_codes=pol.review.reason_codes,
        four_eyes_required_for_decline=eff.segment in pol.review.four_eyes_decline_segments,
        max_appeal_statements=pol.review.max_appeal_statements,
    )


def reason_violations(opts: ReviewOptions, kind: ReasonKind, reason_code: str) -> list[Violation]:
    allowed: tuple[str, ...] = getattr(opts.reason_codes, kind)
    if reason_code in allowed:
        return []
    return [Violation("/reason_code", f"must be one of the pinned {kind} reason codes")]


def check_approval(
    opts: ReviewOptions,
    *,
    kind: Literal["approve", "appeal_overturn"],
    reason_code: str,
    monthly_limit: Money | None,
    additional_condition_codes: Sequence[str] = (),
) -> ApprovedTerms:
    """The T2 terms an approval (or appeal overturn) grants; raises if outside the bounds."""
    violations = reason_violations(opts, kind, reason_code)
    cap = opts.max_monthly_limit
    limit = monthly_limit or cap
    if limit.currency != cap.currency:
        violations.append(Violation("/monthly_limit/currency", "must be the case currency"))
    if limit.amount_minor > cap.amount_minor:
        violations.append(
            Violation("/monthly_limit/amount_minor", "may not exceed the pinned T2 limit")
        )
    optional = {c.code: c for c in opts.optional_conditions}
    mandatory_codes = {c.code for c in opts.mandatory_conditions}
    extra: list[Condition] = []
    for i, code in enumerate(additional_condition_codes):
        if code in mandatory_codes:
            continue  # already applied
        cond = optional.get(code)
        if cond is None:
            violations.append(
                Violation(f"/additional_condition_codes/{i}", "not a pinned tier2 condition")
            )
        elif cond not in extra:
            extra.append(cond)
    if violations:
        raise DecisionOutsidePolicyError(violations)
    return ApprovedTerms(limit, (*opts.mandatory_conditions, *extra))
