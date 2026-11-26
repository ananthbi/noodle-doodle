"""Core domain models. Everything that crosses a boundary is a validated pydantic model."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Segment(str, Enum):
    SOLE_PROP = "sole_prop"
    SMB = "smb"
    ENTERPRISE = "enterprise"


class Stage(str, Enum):
    CONFIRM = "confirm"                  # agent drafted a profile, merchant confirms
    VERIFY = "verify"                    # checks running / documents requested
    IN_REVIEW = "in_review"              # tier 3, waiting on a human analyst
    AWAITING_FIRST_TXN = "awaiting_first_txn"
    LIVE = "live"                        # first transaction received
    DECLINED = "declined"
    UNSUPPORTED = "unsupported_region"


class Tier(str, Enum):
    AUTO_APPROVE = "tier1_auto_approve"
    CONDITIONAL = "tier2_conditional"
    REVIEW = "tier3_review"
    DECLINE = "decline"


TIER_ORDER = [Tier.AUTO_APPROVE, Tier.CONDITIONAL, Tier.REVIEW, Tier.DECLINE]


class MerchantProfile(BaseModel):
    """What the agent believes about the merchant. Note: no decision fields exist here,
    so nothing the LLM extracts can ever set a risk tier or an approval."""
    business_name: str | None = None
    description: str = ""
    industry_id: str | None = None
    industry_confidence: float = 0.0
    segment: Segment | None = None
    region_id: str | None = None
    channels: list[str] = Field(default_factory=list)
    web_url: str | None = None
    expected_monthly_volume: float | None = None


class CheckResult(BaseModel):
    check: str
    status: str  # pass | warn | fail | needs_document | review
    detail: str = ""
    source: str = ""


class Signal(BaseModel):
    code: str
    weight: int
    detail: str = ""
    source: str = ""


class Decision(BaseModel):
    tier: Tier
    risk_score: int
    reasons: list[str]
    monthly_limit: float | None = None
    currency: str = "USD"
    conditions: list[str] = Field(default_factory=list)
    policy_version: str
    decided_by: str = "policy_engine"


class Message(BaseModel):
    role: str  # merchant | agent | system
    text: str
    at: datetime = Field(default_factory=utcnow)


class Case(BaseModel):
    id: str
    stage: Stage = Stage.CONFIRM
    profile: MerchantProfile = Field(default_factory=MerchantProfile)
    plan: list[str] = Field(default_factory=list)          # required checks for this merchant
    checks: list[CheckResult] = Field(default_factory=list)
    signals: list[Signal] = Field(default_factory=list)
    documents: dict[str, str] = Field(default_factory=dict)  # check -> vault token (never raw)
    decision: Decision | None = None
    integration: dict[str, Any] | None = None
    review: dict[str, Any] | None = None
    messages: list[Message] = Field(default_factory=list)
    nudges: list[dict[str, Any]] = Field(default_factory=list)
    experiment_arm: str | None = None
    flags: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    first_txn_at: datetime | None = None

    def say(self, role: str, text: str) -> None:
        self.messages.append(Message(role=role, text=text))
        self.updated_at = utcnow()

    def pending_documents(self) -> list[str]:
        return [c.check for c in self.checks if c.status == "needs_document"]
