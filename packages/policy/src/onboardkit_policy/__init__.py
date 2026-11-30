"""OnboardKit policy engine (Policy lane). The only producer of ``Decision`` (ADR-0001).

Pure and deterministic: no I/O except reading pack files in ``loader``. Callers own telemetry (wrap
``compose``/``decide`` in spans) and must fail closed (any ``PolicyError`` at decision time -> T3).
"""

from .bundle import Bundle, canonical_json, make_bundle
from .compose import compose
from .corroboration import corroboration, industries_for_code
from .engine import decide, inputs_hash
from .errors import (
    GuardrailError,
    GuardrailViolation,
    OverlayError,
    PackValidationError,
    PolicyError,
)
from .guardrails import guardrail_violations
from .loader import Proposal, load_bundle, load_schemas, read_proposal
from .models import (
    CheckResult,
    Condition,
    Decision,
    EffectivePolicy,
    IndustryCode,
    LimitsMinor,
    MerchantProfile,
    Money,
    RiskItem,
    Segment,
    Signal,
    Tier,
    Unsupported,
)
from .overlay import TenantOverlay, apply_overlay, apply_proposal, patch_document
from .review import (
    ApprovedTerms,
    DecisionOutsidePolicyError,
    ReviewOptions,
    Violation,
    check_approval,
    reason_violations,
    review_options,
)
from .templates import render_condition, render_decision, render_template

__all__ = [
    "ApprovedTerms",
    "Bundle",
    "CheckResult",
    "Condition",
    "Decision",
    "DecisionOutsidePolicyError",
    "EffectivePolicy",
    "GuardrailError",
    "GuardrailViolation",
    "IndustryCode",
    "LimitsMinor",
    "MerchantProfile",
    "Money",
    "OverlayError",
    "PackValidationError",
    "PolicyError",
    "Proposal",
    "ReviewOptions",
    "RiskItem",
    "Segment",
    "Signal",
    "TenantOverlay",
    "Tier",
    "Unsupported",
    "Violation",
    "apply_overlay",
    "apply_proposal",
    "canonical_json",
    "check_approval",
    "compose",
    "corroboration",
    "decide",
    "guardrail_violations",
    "industries_for_code",
    "inputs_hash",
    "load_bundle",
    "load_schemas",
    "make_bundle",
    "patch_document",
    "read_proposal",
    "reason_violations",
    "render_condition",
    "render_decision",
    "render_template",
    "review_options",
]
