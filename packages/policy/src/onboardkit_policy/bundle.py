"""Composed, content-addressed policy bundles (ADR-0002 versioning and pinning)."""

from __future__ import annotations

import hashlib
import json
import string
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from .errors import PackValidationError
from .packs import (
    REQUIRED_TEMPLATES,
    TEMPLATE_VARIABLES,
    UNKNOWN_INDUSTRY,
    BundleDocument,
    CountryBlock,
    GlobalPolicy,
    IndustryPack,
    Integration,
    RegionPack,
    SegmentPack,
)


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, no whitespace, UTF-8, no NaN."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Bundle:
    """An immutable composed bundle.

    ``hash`` covers the policy content only (not the tenant id), so two tenants with identical
    effective configuration share a hash.
    """

    document: BundleDocument
    hash: str
    version: str
    tenant_id: str | None = None

    @property
    def policy(self) -> GlobalPolicy:
        return self.document.policy

    @property
    def regions(self) -> Mapping[str, RegionPack]:
        return self.document.regions

    @property
    def industries(self) -> Mapping[str, IndustryPack]:
        return self.document.industries

    @property
    def segments(self) -> Mapping[str, SegmentPack]:
        return self.document.segments

    @property
    def integrations(self) -> tuple[Integration, ...]:
        return self.document.integrations

    def to_document(self) -> dict[str, Any]:
        """Canonical document copy; ``make_bundle(b.to_document())`` reproduces ``b``."""
        doc: dict[str, Any] = self.document.model_dump(mode="json", exclude_none=True)
        return doc

    def canonical_json(self) -> str:
        return canonical_json(self.to_document())

    def find_country(self, country: str) -> tuple[RegionPack, CountryBlock] | None:
        for region_id in sorted(self.regions):
            region = self.regions[region_id]
            block = region.countries.get(country)
            if block is not None:
                return region, block
        return None


def make_bundle(document: Mapping[str, Any], tenant_id: str | None = None) -> Bundle:
    """Parse, cross-validate and hash a composed document. Raises ``PackValidationError``."""
    try:
        parsed = BundleDocument.model_validate(document)
    except ValidationError as exc:
        raise PackValidationError(
            [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
        ) from exc
    errors = cross_field_errors(parsed)
    if errors:
        raise PackValidationError(errors)
    text = canonical_json(parsed.model_dump(mode="json", exclude_none=True))
    digest = sha256_hex(text)
    return Bundle(
        document=parsed,
        hash=digest,
        version=f"{parsed.policy.version}+{digest[:12]}",
        tenant_id=tenant_id,
    )


def cross_field_errors(doc: BundleDocument) -> list[str]:
    """Rules JSON Schema cannot express (see the policy/region/integrations schema descriptions)."""
    errors: list[str] = []
    errors += _policy_errors(doc.policy)
    unknown = [i for i in doc.policy.corroboration_required_industries if i not in doc.industries]
    if unknown:
        errors.append(f"policy.corroboration_required_industries: unknown industries {unknown}")
    errors += _m2_errors(doc)
    if UNKNOWN_INDUSTRY not in doc.industries:
        errors.append(f"industry pack '{UNKNOWN_INDUSTRY}' is required as the fallback")
    for key, ind in doc.industries.items():
        if ind.id != key:
            errors.append(f"industries.{key}: id '{ind.id}' does not match its key")
    for key, seg in doc.segments.items():
        if seg.id.value != key:
            errors.append(f"segments.{key}: id '{seg.id.value}' does not match its key")
    integration_ids = [i.id for i in doc.integrations]
    dupes = sorted({i for i in integration_ids if integration_ids.count(i) > 1})
    if dupes:
        errors.append(f"integrations: duplicate ids {dupes}")
    for ind in doc.industries.values():
        missing = [p for p in ind.integration_preferences if p not in integration_ids]
        if missing:
            errors.append(f"industries.{ind.id}: unknown integration_preferences {missing}")
    seen_countries: dict[str, str] = {}
    for key, region in doc.regions.items():
        if region.id != key:
            errors.append(f"regions.{key}: id '{region.id}' does not match its key")
        errors += _region_errors(region, doc, seen_countries)
    return errors


def _policy_errors(pol: GlobalPolicy) -> list[str]:
    errors: list[str] = []
    if pol.thresholds.auto_approve_max > pol.thresholds.conditional_max:
        errors.append("policy.thresholds: auto_approve_max must be <= conditional_max")
    if pol.sanctions.review_min_score >= pol.sanctions.auto_decline_min_score:
        errors.append("policy.sanctions: review_min_score must be < auto_decline_min_score")
    unweighted = [s for s in pol.force_review_signals if s not in pol.signal_weights]
    if unweighted:
        errors.append(f"policy.force_review_signals without a weight: {unweighted}")
    for tid, outcome in REQUIRED_TEMPLATES.items():
        tpl = pol.decision_templates.get(tid)
        if tpl is None:
            errors.append(f"policy.decision_templates: required template '{tid}' is missing")
        elif tpl.outcome != outcome:
            errors.append(f"policy.decision_templates.{tid}: outcome must be '{outcome}'")
    for cond in (*pol.tier2_conditions, *pol.post_review_conditions):
        if cond.template_id not in pol.decision_templates:
            errors.append(f"condition '{cond.code}': unknown template_id '{cond.template_id}'")
    for tid, tpl in pol.decision_templates.items():
        undeclared = sorted(set(tpl.variables) - TEMPLATE_VARIABLES)
        if undeclared:
            errors.append(f"policy.decision_templates.{tid}: unknown variables {undeclared}")
        fields = {f for _, f, _, _ in string.Formatter().parse(tpl.text) if f is not None}
        unused = sorted(fields - set(tpl.variables))
        if unused:
            errors.append(f"policy.decision_templates.{tid}: text uses undeclared {unused}")
    return errors


def _m2_errors(doc: BundleDocument) -> list[str]:
    """Web category match, check executors, review settings and vendor industry codes."""
    errors: list[str] = []
    pol = doc.policy
    if pol.web_category_match is not None:
        refs = set(pol.web_category_match.conflicting_industries)
        for conflicts in pol.web_category_match.conflicting_industries.values():
            refs |= set(conflicts)
        unknown = sorted(refs - set(doc.industries))
        if unknown:
            errors.append(f"policy.web_category_match: unknown industries {unknown}")
    for name, ctype in pol.check_types.items():
        if ctype.web_policy_scan is None:  # the only executor (web_policy_scan) needs them
            errors.append(f"policy.check_types.{name}: web_policy_scan parameters are required")
    if pol.review is not None:
        missing = [s.value for s in pol.review.four_eyes_decline_segments]
        missing = [s for s in missing if s not in doc.segments]
        if missing:
            errors.append(f"policy.review.four_eyes_decline_segments: unknown segments {missing}")
    # One NAICS prefix in two industries makes the vendor code ambiguous (no corroboration).
    owners: dict[str, str] = {}
    for ind in doc.industries.values():
        for prefix in ind.naics or ():
            if prefix in owners:
                errors.append(f"industries.{ind.id}.naics: '{prefix}' is also in {owners[prefix]}")
            owners.setdefault(prefix, ind.id)
    return errors


def _region_errors(region: RegionPack, doc: BundleDocument, seen: dict[str, str]) -> list[str]:
    errors: list[str] = []
    refs = [*region.prohibited_industries, *region.restricted_industries]
    for seg in region.segment_checks:
        if seg.value not in doc.segments:
            errors.append(f"regions.{region.id}.segment_checks: no segment pack '{seg.value}'")
    for cc, block in region.countries.items():
        if cc in seen:
            errors.append(f"country {cc} appears in regions '{seen[cc]}' and '{region.id}'")
        seen[cc] = region.id
        refs += [*block.prohibited_industries, *block.restricted_industries]
    unknown = sorted({r for r in refs if r not in doc.industries})
    if unknown:
        errors.append(f"regions.{region.id}: references unknown industries {unknown}")
    return errors
