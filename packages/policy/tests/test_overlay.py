"""apply_overlay / patch_document: explicit list operators, no silent replacement (ADR-0002)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from onboardkit_policy import (
    Bundle,
    GuardrailError,
    OverlayError,
    PackValidationError,
    TenantOverlay,
    apply_overlay,
    apply_proposal,
    patch_document,
)

APPROVAL = {
    "approved_by": "idp|platform-approver-0001",
    "approved_at": "2026-11-27T00:00:00Z",
    "reference": "https://example.invalid/pr/1",
}


def overlay(overrides: dict[str, Any], approved: bool = False) -> TenantOverlay:
    return TenantOverlay.model_validate(
        {
            "tenant_id": "ten_test",
            "platform_approved": approved,
            "approval": APPROVAL if approved else None,
            "overrides": overrides,
        }
    )


def patched(baseline: Bundle, overrides: dict[str, Any]) -> dict[str, Any]:
    return patch_document(baseline.to_document(), overrides)


def test_empty_overlay_is_identity(baseline: Bundle) -> None:
    result = apply_overlay(baseline, overlay({}))
    assert result.hash == baseline.hash
    assert result.tenant_id == "ten_test"


def test_scalars_replace_and_maps_merge(baseline: Bundle) -> None:
    doc = patched(
        baseline, {"policy": {"review_sla_hours": 12, "thresholds": {"auto_approve_max": 25}}}
    )
    assert doc["policy"]["review_sla_hours"] == 12
    assert doc["policy"]["thresholds"] == {"auto_approve_max": 25, "conditional_max": 55}


def test_list_add_remove_replace(baseline: Bundle) -> None:
    doc = patched(
        baseline,
        {
            "regions": {
                "na": {
                    "base_checks": {"add": ["identity", "address"], "remove": ["web_presence"]},
                    "prohibited_industries": {"replace": ["weapons", "cbd_nutraceutical"]},
                }
            }
        },
    )
    na = doc["regions"]["na"]
    assert na["base_checks"] == ["identity", "sanctions", "address"]
    assert na["prohibited_industries"] == ["weapons", "cbd_nutraceutical"]


def test_keyed_lists(baseline: Bundle) -> None:
    extra = {
        "code": "extra_hold",
        "template_id": "condition.payout_hold",
        "payout_hold_business_days": 5,
    }
    doc = patched(
        baseline,
        {
            "integrations": {"remove": ["server_api"]},
            "policy": {"tier2_conditions": {"add": [extra]}},
        },
    )
    assert "server_api" not in [i["id"] for i in doc["integrations"]]
    assert [c["code"] for c in doc["policy"]["tier2_conditions"]][-1] == "extra_hold"


def test_open_maps_accept_new_entries_and_templates_replace_whole(baseline: Bundle) -> None:
    doc = patched(
        baseline,
        {
            "policy": {
                "signal_weights": {"no_web_presence": 20},
                "decision_templates": {
                    "decision.t1_approved": {"outcome": "approved", "text": "Welcome aboard."}
                },
            },
            "regions": {
                "na": {
                    "countries": {
                        "US": {
                            "documents": {"address": "Proof of address"},
                            "segment_checks": {"sole_prop": {"add": ["address"]}},
                        }
                    }
                }
            },
        },
    )
    assert doc["policy"]["decision_templates"]["decision.t1_approved"] == {
        "outcome": "approved",
        "text": "Welcome aboard.",
    }
    assert doc["regions"]["na"]["countries"]["US"]["segment_checks"] == {"sole_prop": ["address"]}
    assert doc["regions"]["na"]["countries"]["US"]["documents"]["address"] == "Proof of address"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"regions": {"na": {"base_checks": ["identity"]}}}, "bare list"),
        ({"regions": {"na": {"base_checks": "identity"}}}, "lists change only via"),
        ({"regions": {"na": {"base_checks": {}}}}, "lists change only via"),
        ({"regions": {"na": {"base_checks": {"append": ["x"]}}}}, "lists change only via"),
        (
            {"regions": {"na": {"base_checks": {"replace": ["identity"], "add": ["x"]}}}},
            "cannot be combined",
        ),
        ({"regions": {"na": {"base_checks": {"remove": ["nope"]}}}}, "not present"),
        (
            {"integrations": {"add": [{"id": "payment_link", "name": "Dup"}]}},
            "already present",
        ),
        ({"industries": {"nope": {"base_risk": 1}}}, "unknown target"),
        ({"regions": {"na": {"countries": {"MX": {"risk": 1}}}}}, "unknown target"),
        ({"policy": {"version": {"major": 2}}}, "scalar with a mapping"),
    ],
)
def test_bad_patches(baseline: Bundle, overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(OverlayError, match=message):
        patched(baseline, overrides)


def test_patch_producing_invalid_shape_is_rejected(baseline: Bundle) -> None:
    with pytest.raises(PackValidationError):
        apply_overlay(
            baseline, overlay({"regions": {"na": {"countries": {"US": {"risk": "high"}}}}})
        )


def test_tightening_overlay_is_accepted(baseline: Bundle) -> None:
    result = apply_overlay(
        baseline,
        overlay(
            {
                "policy": {"thresholds": {"auto_approve_max": 20}},
                "regions": {
                    "na": {"countries": {"US": {"limits_minor": {"tier1_monthly": 100_000}}}}
                },
                "industries": {"travel_ticketing": {"requires_review": True}},
            }
        ),
    )
    assert result.hash != baseline.hash
    assert result.policy.thresholds.auto_approve_max == 20


def test_loosening_overlay_needs_platform_approval(baseline: Bundle) -> None:
    loosen = {
        "policy": {"thresholds": {"auto_approve_max": 45}},
        "regions": {"na": {"base_checks": {"remove": ["web_presence"]}}},
    }
    with pytest.raises(GuardrailError) as info:
        apply_overlay(baseline, overlay(loosen))
    assert {v.code for v in info.value.violations} == {"threshold_raised", "check_removed"}
    assert "check_removed at regions.na.base_checks[web_presence]" in str(info.value)
    approved = apply_overlay(baseline, overlay(loosen, approved=True))
    assert approved.policy.thresholds.auto_approve_max == 45


def test_platform_approved_requires_approval_record() -> None:
    with pytest.raises(ValidationError, match="requires an approval record"):
        TenantOverlay(tenant_id="ten_test", platform_approved=True, overrides={})


def test_apply_proposal_adds_packs_and_reports_flags(baseline: Bundle) -> None:
    region = baseline.to_document()["regions"]["na"] | {"id": "zz", "countries": {}}
    region["countries"] = {"MX": baseline.to_document()["regions"]["na"]["countries"]["US"]}
    candidate, flags = apply_proposal(
        baseline,
        {"regions": {"zz": region}},
        {"policy": {"review_sla_hours": 8}},
    )
    assert "zz" in candidate.regions
    assert candidate.policy.review_sla_hours == 8
    assert [v.code for v in flags] == ["region_added"]


def test_apply_proposal_rejects_existing_pack(baseline: Bundle) -> None:
    weapons = baseline.to_document()["industries"]["weapons"]
    with pytest.raises(OverlayError, match="already exists"):
        apply_proposal(baseline, {"industries": {"weapons": weapons}}, {})


def test_corroboration_list_removal_needs_platform_approval(baseline: Bundle) -> None:
    """T-L3: a tenant overlay cannot silently drop the near-restricted corroboration requirement;
    adding an industry (tightening) is fine."""
    drop = {"policy": {"corroboration_required_industries": {"remove": ["food_beverage"]}}}
    with pytest.raises(GuardrailError) as err:
        apply_overlay(baseline, overlay(drop))
    assert [v.code for v in err.value.violations] == ["corroboration_industry_removed"]
    add = {"policy": {"corroboration_required_industries": {"add": ["travel_ticketing"]}}}
    tightened = apply_overlay(baseline, overlay(add))
    assert tightened.policy.corroboration_required_industries == (
        "food_beverage",
        "travel_ticketing",
    )
