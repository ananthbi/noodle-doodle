"""OnboardKit policy engine (Policy lane). The only producer of ``Decision`` (ADR-0001).

Pure and deterministic: no I/O except reading pack files in ``loader``. Callers own telemetry (wrap
``compose``/``decide`` in spans) and must fail closed (any ``PolicyError`` at decision time -> T3).
"""

from .bundle import Bundle, canonical_json, make_bundle
from .compose import compose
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
from .templates import render_condition, render_decision, render_template

__all__ = [
    "Bundle",
    "CheckResult",
    "Condition",
    "Decision",
    "EffectivePolicy",
    "GuardrailError",
    "GuardrailViolation",
    "LimitsMinor",
    "MerchantProfile",
    "Money",
    "OverlayError",
    "PackValidationError",
    "PolicyError",
    "Proposal",
    "RiskItem",
    "Segment",
    "Signal",
    "TenantOverlay",
    "Tier",
    "Unsupported",
    "apply_overlay",
    "apply_proposal",
    "canonical_json",
    "compose",
    "decide",
    "guardrail_violations",
    "inputs_hash",
    "load_bundle",
    "load_schemas",
    "make_bundle",
    "patch_document",
    "read_proposal",
    "render_condition",
    "render_decision",
    "render_template",
]
