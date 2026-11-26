"""Policy packs: the configuration layer that makes the framework industry- and region-agnostic.

Effective policy for a merchant = region pack + industry pack + segment pack + global policy.
Adding a market or an industry is a YAML file, not a code change.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from .models import MerchantProfile

DEFAULT_PACK_DIR = Path(os.environ.get("ONBOARDKIT_PACKS", Path(__file__).resolve().parent.parent / "packs"))
UNKNOWN_INDUSTRY = "_unknown"


class RegionPack(BaseModel):
    id: str
    name: str
    currency: str
    risk: int = 0
    keywords: list[str] = Field(default_factory=list)
    base_checks: list[str]
    segment_checks: dict[str, list[str]] = Field(default_factory=dict)
    prohibited_industries: list[str] = Field(default_factory=list)
    restricted_industries: list[str] = Field(default_factory=list)
    limits: dict[str, float]  # tier1_monthly, tier2_monthly
    documents: dict[str, str] = Field(default_factory=dict)


class IndustryPack(BaseModel):
    id: str
    name: str
    mcc: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    base_risk: int
    requires_review: bool = False
    prohibited: bool = False
    extra_checks: list[str] = Field(default_factory=list)
    integration_preferences: list[str] = Field(default_factory=list)


class SegmentPack(BaseModel):
    id: str
    name: str
    risk: int = 0
    keywords: list[str] = Field(default_factory=list)
    limit_multiplier: float = 1.0


class IntegrationOption(BaseModel):
    id: str
    name: str
    channels: list[str]
    segments: list[str]
    effort: str
    time_to_live: str
    description: str


class GlobalPolicy(BaseModel):
    version: str
    thresholds: dict[str, int]          # auto_approve_max, conditional_max
    signal_weights: dict[str, int]
    force_review_signals: list[str] = Field(default_factory=list)
    tier2_conditions: list[str] = Field(default_factory=list)
    review_sla_hours: int = 24
    simulation: dict[str, Any] = Field(default_factory=dict)


@dataclass
class EffectivePolicy:
    region: RegionPack
    industry: IndustryPack
    segment: SegmentPack
    required_checks: list[str]
    base_risk: int
    prohibited: bool
    restricted: bool
    version: str
    risk_breakdown: dict[str, int] = field(default_factory=dict)


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class PackRegistry:
    """Loads, validates and composes packs. Immutable once built; overrides return a new registry."""

    def __init__(self, raw: dict[str, Any]):
        self.raw = raw
        self.regions = {k: RegionPack(**v) for k, v in raw.get("regions", {}).items()}
        self.industries = {k: IndustryPack(**v) for k, v in raw.get("industries", {}).items()}
        self.segments = {k: SegmentPack(**v) for k, v in raw.get("segments", {}).items()}
        self.integrations = {k: IntegrationOption(**v) for k, v in raw.get("integrations", {}).items()}
        self.policy = GlobalPolicy(**raw["policy"])
        digest = hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()[:10]
        self.version = f"{self.policy.version}+{digest}"
        self._validate()

    # ---------- loading ----------
    @classmethod
    def load(cls, pack_dir: str | Path = DEFAULT_PACK_DIR) -> "PackRegistry":
        d = Path(pack_dir)
        raw: dict[str, Any] = {"regions": {}, "industries": {}, "segments": {}}
        for kind in ("regions", "industries", "segments"):
            for f in sorted((d / kind).glob("*.yaml")):
                data = yaml.safe_load(f.read_text())
                raw[kind][data["id"]] = data
        raw["integrations"] = {i["id"]: i for i in yaml.safe_load((d / "integrations.yaml").read_text())}
        raw["policy"] = yaml.safe_load((d / "policy.yaml").read_text())
        return cls(raw)

    def with_overrides(self, override: dict[str, Any]) -> "PackRegistry":
        """Used by the policy studio: apply a proposal on top of the live packs."""
        return PackRegistry(_deep_merge(self.raw, override))

    def _validate(self) -> None:
        errors = []
        if UNKNOWN_INDUSTRY not in self.industries:
            errors.append(f"industry pack '{UNKNOWN_INDUSTRY}' is required as a fallback")
        for r in self.regions.values():
            for ind in r.prohibited_industries + r.restricted_industries:
                if ind not in self.industries:
                    errors.append(f"region {r.id} references unknown industry {ind}")
            for tier in ("tier1_monthly", "tier2_monthly"):
                if tier not in r.limits:
                    errors.append(f"region {r.id} missing limit {tier}")
        for i in self.industries.values():
            for pref in i.integration_preferences:
                if pref not in self.integrations:
                    errors.append(f"industry {i.id} references unknown integration {pref}")
        t = self.policy.thresholds
        if not t.get("auto_approve_max", 0) < t.get("conditional_max", 0):
            errors.append("policy thresholds must satisfy auto_approve_max < conditional_max")
        if errors:
            raise ValueError("Invalid packs:\n- " + "\n- ".join(errors))

    # ---------- composition ----------
    def compose(self, profile: MerchantProfile) -> EffectivePolicy | None:
        """Returns None when the region is not supported (no pack)."""
        region = self.regions.get(profile.region_id or "")
        if region is None:
            return None
        industry = self.industries.get(profile.industry_id or "", self.industries[UNKNOWN_INDUSTRY])
        seg_id = profile.segment.value if profile.segment else "smb"
        segment = self.segments[seg_id]
        checks: list[str] = []
        for c in region.base_checks + region.segment_checks.get(seg_id, []) + industry.extra_checks:
            if c not in checks:
                checks.append(c)
        breakdown = {f"industry:{industry.id}": industry.base_risk, f"segment:{segment.id}": segment.risk,
                     f"region:{region.id}": region.risk}
        return EffectivePolicy(
            region=region, industry=industry, segment=segment, required_checks=checks,
            base_risk=sum(breakdown.values()),
            prohibited=industry.prohibited or industry.id in region.prohibited_industries,
            restricted=industry.requires_review or industry.id in region.restricted_industries,
            version=self.version, risk_breakdown=breakdown,
        )

    def document_label(self, region_id: str | None, check: str) -> str:
        r = self.regions.get(region_id or "")
        if r and check in r.documents:
            return r.documents[check]
        return check.replace("_", " ").capitalize()
