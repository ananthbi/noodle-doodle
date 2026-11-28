"""Policy errors. Callers fail closed: any of these at decision time means T3."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


class PolicyError(Exception):
    """Base class for policy errors."""


class PackValidationError(PolicyError):
    """Packs, overlays or proposals failed schema or cross-field validation."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        super().__init__("invalid policy packs:\n- " + "\n- ".join(self.errors))


class OverlayError(PackValidationError):
    """A patch could not be applied (bare list, unknown target, bad list operator)."""


@dataclass(frozen=True, slots=True)
class GuardrailViolation:
    code: str
    path: str

    def __str__(self) -> str:
        return f"{self.code} at {self.path}"


class GuardrailError(PolicyError):
    """An overlay loosens past the platform guardrails without ``platform_approved: true``."""

    def __init__(self, violations: Sequence[GuardrailViolation]) -> None:
        self.violations: tuple[GuardrailViolation, ...] = tuple(violations)
        super().__init__(
            "overlay loosens platform guardrails without platform approval:\n- "
            + "\n- ".join(str(v) for v in self.violations)
        )
