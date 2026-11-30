"""M2 providers: Middesk NAICS normalization, Persona hosted KYB (CA), stateless mock KYB, the
web_policy_scan executor (J4 refund_policy) and the mock server's KYB slices. Synthetic data."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx

from onboardkit_policy import IndustryCode, load_bundle
from onboardkit_policy.packs import WebPolicyScan
from onboardkit_providers.errors import NotFinalError, VendorUnavailableError
from onboardkit_providers.factory import MOCK_KYB_TEMPLATE_ID, build_providers
from onboardkit_providers.http import VendorHttpClient
from onboardkit_providers.middesk import MiddeskKyb, naics_code
from onboardkit_providers.mock_logic import kyb_naics
from onboardkit_providers.mocks import MockKyb, MockKyc
from onboardkit_providers.models import KybSubject
from onboardkit_providers.persona import PersonaKyc, business_checks, persona_headers
from onboardkit_providers.protocols import HostedKybProvider
from onboardkit_providers.settings import ProviderSettings
from onboardkit_providers.web_policy import (
    FetchedPage,
    assess_web_policy,
    candidate_urls,
    term_hits,
)

CASE = "case_0190f5b2-7c1e-7a00-8000-000000000001"
TENANT = "ten_default"
MakeClient = Callable[..., VendorHttpClient]


# ---------------------------------------------------------------- Middesk NAICS
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({}, None),
        ({"industry_classification": "x"}, None),
        ({"industry_classification": {"categories": "x"}}, None),
        ({"industry_classification": {"categories": ["x"]}}, None),
        (
            {"industry_classification": {"categories": [{"classification_system": "SIC"}]}},
            None,
        ),
        ({"industry_classification": {"categories": [{"code": "not-a-code"}]}}, None),
        ({"industry_classification": {"categories": [{"code": "722511"}]}}, "722511"),
        ({"industry_classification": {"categories": [{"naics_code": 513210}]}}, "513210"),
        (
            {
                "industry_classification": {
                    "categories": [
                        {"classification_system": "SIC", "code": "5812"},
                        {"classification_system": "naics", "category": "5615"},
                    ]
                }
            },
            "5615",
        ),
    ],
)
def test_naics_code_normalization(body: dict[str, Any], expected: str | None) -> None:
    got = naics_code(body)
    assert (got.code if got else None) == expected


@respx.mock
async def test_middesk_result_carries_naics(make_client: MakeClient) -> None:
    respx.get("https://mid.test/v1/businesses/b1").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "b1",
                "status": "approved",
                "industry_classification": {"categories": [{"code": "722511"}]},
            },
        )
    )
    result = await MiddeskKyb(make_client("middesk", "https://mid.test")).get_result("b1")
    assert (result.check, result.status) == ("business_registration", "pass")
    assert result.industry_code == IndustryCode(scheme="naics", code="722511")


# ---------------------------------------------------------------- Persona hosted KYB
def _persona(make_client: MakeClient, kyb_template: str = "itmpl_kyb") -> PersonaKyc:
    client = make_client(
        "persona",
        "https://persona.test",
        headers={**persona_headers(), "Authorization": "Bearer k"},
    )
    return PersonaKyc(
        client,
        template_id="itmpl_test",
        hosted_base_url="https://hosted.test",
        webhook_secret="s",
        kyb_template_id=kyb_template,
    )


@respx.mock
async def test_persona_business_inquiry_contract(make_client: MakeClient) -> None:
    route = respx.post("https://persona.test/api/v1/inquiries").mock(
        return_value=httpx.Response(201, json={"data": {"type": "inquiry", "id": "inq_Kyb1"}})
    )
    persona = _persona(make_client)
    assert isinstance(persona, HostedKybProvider)
    ref = await persona.create_business_inquiry(CASE, TENANT)
    sent = route.calls.last.request
    assert json.loads(sent.content)["data"]["attributes"] == {
        "inquiry-template-id": "itmpl_kyb",
        "reference-id": CASE,
    }
    # A different idempotency key from the identity inquiry of the same case.
    await persona.create_inquiry(CASE, TENANT)
    keys = {c.request.headers["Idempotency-Key"] for c in route.calls}
    assert len(keys) == 2
    assert ref.hosted_url == "https://hosted.test/verify?inquiry-id=inq_Kyb1"

    respx.get("https://persona.test/api/v1/inquiries/inq_Kyb1").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {"id": "inq_Kyb1", "attributes": {"status": "approved"}},
                "included": [
                    {
                        "type": "verification/business-registrations-lookup",
                        "attributes": {"status": "passed"},
                    },
                    {"type": "verification/business-tin", "attributes": {"status": "failed"}},
                ],
            },
        )
    )
    got = {r.check: r.status for r in await persona.get_business_checks("inq_Kyb1")}
    assert got == {
        "business_registration": "pass",
        "business_number": "fail",
        "beneficial_owners": "pass",
    }


async def test_persona_business_inquiry_fails_closed_without_template(
    make_client: MakeClient,
) -> None:
    with pytest.raises(VendorUnavailableError):
        await _persona(make_client, kyb_template="").create_business_inquiry(CASE, TENANT)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"data": {"attributes": {"status": "needs_review"}}, "included": "x"},
            {"business_registration": "review", "business_number": "review"},
        ),
        (
            {
                "data": {"attributes": {"status": "expired"}},
                "included": [
                    "x",
                    {"type": "verification/government-id", "attributes": {"status": "passed"}},
                    {"type": "verification/business-lookup", "attributes": {"status": "weird"}},
                    {"type": "verification/business-number", "attributes": {"status": "passed"}},
                    {"type": "verification/business-other", "attributes": {"status": "passed"}},
                    {"type": "verification/business-lookup"},
                ],
            },
            {"business_registration": "error", "business_number": "pass"},
        ),
    ],
)
def test_business_checks_mapping(body: dict[str, Any], expected: dict[str, str]) -> None:
    got = {r.check: r for r in business_checks(body, "persona")}
    assert {k: got[k].status for k in expected} == expected
    if body["data"]["attributes"]["status"] == "expired":
        assert got["business_registration"].error_code == "inquiry_expired"
        assert got["business_number"].error_code is None


def test_business_checks_not_final_or_invalid() -> None:
    with pytest.raises(NotFinalError):
        business_checks({"data": {"attributes": {"status": "pending"}}}, "persona")
    with pytest.raises(Exception, match="missing status"):
        business_checks({"data": "x"}, "persona")


# ---------------------------------------------------------------- mocks
async def test_mock_hosted_kyb_and_stateless_mock_kyb() -> None:
    kyc = MockKyc("whsec_test")
    ref = await kyc.create_business_inquiry(CASE, TENANT)
    assert ref.id != (await kyc.create_inquiry(CASE, TENANT)).id
    with pytest.raises(NotFinalError):
        await kyc.get_business_checks(ref.id)
    kyc.complete(ref.id, "approved")
    assert {r.status for r in await kyc.get_business_checks(ref.id)} == {"pass"}

    # Created by one instance (the vault) and read by another (the worker).
    created = await MockKyb().verify(KybSubject(external_id=CASE, legal_name="Tacos Al Sol LLC"))
    result = await MockKyb().get_result(created.id)
    assert result.status == "pass"
    assert result.industry_code == IndustryCode(scheme="naics", code="722330")
    plain = await MockKyb().verify(KybSubject(external_id=CASE, legal_name="Shell Holdings Inc"))
    unclassified = await MockKyb().get_result(plain.id)
    assert (unclassified.status, unclassified.industry_code) == ("review", None)
    assert kyb_naics("Northern Lights Software Inc") == "513210"


def test_factory_exposes_hosted_kyb() -> None:
    mock = build_providers(ProviderSettings(env="test"))
    assert isinstance(mock.kyb_hosted, MockKyc)
    served = build_providers(ProviderSettings(env="test", mock_vendor_url="http://mock.test"))
    assert isinstance(served.kyb_hosted, PersonaKyc)
    assert MOCK_KYB_TEMPLATE_ID.endswith("_kyb")


# ---------------------------------------------------------------- web_policy_scan (J4)
@pytest.fixture(scope="module")
def refund_scan() -> WebPolicyScan:
    from pathlib import Path

    bundle = load_bundle(Path(__file__).resolve().parents[3] / "packs")
    scan = bundle.policy.check_types["refund_policy"].web_policy_scan
    assert scan is not None
    return scan


def test_refund_policy_found_missing_unreachable(refund_scan: WebPolicyScan) -> None:
    ok = FetchedPage(200, "Our refund policy: cancel up to 48 hours before your tour.", None)
    home = FetchedPage(200, "Kayak tours in the Ozarks. Book now!", None)
    blocked = FetchedPage(None, "", "private_address")
    not_found = FetchedPage(404, "refund", None)
    found = assess_web_policy("refund_policy", [home, ok], refund_scan)
    assert (found.status, found.reason_code) == ("pass", "policy_found")
    missing = assess_web_policy("refund_policy", [home, not_found], refund_scan)
    # Balaji 2026-11-30: a missing refund policy needs a document (T3), not a warning.
    assert (missing.status, missing.reason_code) == ("needs_document", "policy_missing")
    down = assess_web_policy("refund_policy", [blocked, not_found], refund_scan)
    assert (down.status, down.error_code) == ("error", "site_unreachable")


def test_term_hits_and_candidate_urls(refund_scan: WebPolicyScan) -> None:
    assert term_hits("No refunds. Money back guarantee!", ["refunds", "money back", "x"]) == 2
    assert term_hits("prefund", ["refund"]) == 0
    urls = candidate_urls("ozarktours.example/about", refund_scan)
    assert urls[0] == "https://ozarktours.example/about"
    assert "https://ozarktours.example/refund-policy" in urls
    assert all(u.startswith("https://ozarktours.example") for u in urls)


# ---------------------------------------------------------------- mock server slices
async def test_mockserver_kyb_inquiry_and_middesk_naics() -> None:
    """The real Persona/Middesk adapters against the mock vendor server (compose/E2E path)."""
    from onboardkit_providers.mockserver import MockServerSettings, create_app

    app = create_app(
        MockServerSettings(env="test", mock_vendor_public_url="http://mock.public"),
        webhook_transport=httpx.MockTransport(lambda _req: httpx.Response(200)),
    )
    transport = httpx.ASGITransport(app=app)
    settings = ProviderSettings(
        env="test", vendor_mode="mock", mock_vendor_url="http://mock.internal"
    )
    providers = build_providers(settings, transport=transport)
    try:
        ref = await providers.kyb_hosted.create_business_inquiry(CASE, TENANT)
        with pytest.raises(NotFinalError):
            await providers.kyb_hosted.get_business_checks(ref.id)
        async with httpx.AsyncClient(transport=transport, base_url="http://mock.public") as b:
            done = await b.get(f"/persona/verify/{ref.id}/complete", params={"outcome": "approved"})
            assert done.status_code == 200
        got = {r.check: r.status for r in await providers.kyb_hosted.get_business_checks(ref.id)}
        assert got == {
            "business_registration": "pass",
            "business_number": "pass",
            "beneficial_owners": "pass",
        }
        biz = await providers.kyb.verify(
            KybSubject(external_id=CASE, legal_name="Hemp Wellness Co")
        )
        result = await providers.kyb.get_result(biz.id)
        assert result.industry_code == IndustryCode(scheme="naics", code="325411")
    finally:
        await providers.aclose()
