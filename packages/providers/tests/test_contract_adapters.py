"""Adapter contract tests: request shape we send + mapping of (doc-derived) vendor responses."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx

from onboardkit_providers.errors import NotFinalError, VendorResponseInvalidError
from onboardkit_providers.http import VendorHttpClient
from onboardkit_providers.middesk import MiddeskKyb
from onboardkit_providers.models import KybSubject, ScreeningSubject
from onboardkit_providers.opensanctions import OpenSanctionsScreening, secondary_attribute_match
from onboardkit_providers.paypal import (
    PayPalPayments,
    decimal_to_minor,
    minor_to_decimal,
    parse_paypal_webhook,
)
from onboardkit_providers.persona import PersonaKyc, persona_headers
from onboardkit_providers.signing import persona_sign

CASE = "case_0190f5b2-7c1e-7a00-8000-000000000001"
TENANT = "ten_default"
MakeClient = Callable[..., VendorHttpClient]


# ---------------------------------------------------------------- Persona
def _persona(make_client: MakeClient) -> PersonaKyc:
    client = make_client(
        "persona",
        "https://persona.test",
        headers={**persona_headers(), "Authorization": "Bearer k"},
    )
    return PersonaKyc(
        client, template_id="itmpl_test", hosted_base_url="https://hosted.test", webhook_secret="s"
    )


@respx.mock
async def test_persona_create_inquiry_contract(make_client: MakeClient, fx: Any) -> None:
    route = respx.post("https://persona.test/api/v1/inquiries").mock(
        return_value=httpx.Response(201, json=fx.json("persona_inquiry_created.json"))
    )
    ref = await _persona(make_client).create_inquiry(CASE, TENANT)
    sent = route.calls.last.request
    assert sent.headers["Persona-Version"] == "2023-01-05"
    assert sent.headers["Authorization"] == "Bearer k"
    assert len(sent.headers["Idempotency-Key"]) == 40
    assert json.loads(sent.content) == {
        "data": {"attributes": {"inquiry-template-id": "itmpl_test", "reference-id": CASE}}
    }
    assert ref.id == "inq_SyntheticA1b2C3d4"
    assert ref.hosted_url == "https://hosted.test/verify?inquiry-id=inq_SyntheticA1b2C3d4"
    # Same case -> same key (idempotent retry across workflow replays).
    await _persona(make_client).create_inquiry(CASE, TENANT)
    assert route.calls[0].request.headers["Idempotency-Key"] == sent.headers["Idempotency-Key"]


@respx.mock
async def test_persona_get_inquiry_maps_status_and_tin(make_client: MakeClient, fx: Any) -> None:
    respx.get("https://persona.test/api/v1/inquiries/inq_SyntheticA1b2C3d4").mock(
        return_value=httpx.Response(200, json=fx.json("persona_inquiry_approved.json"))
    )
    kyc = _persona(make_client)
    identity = await kyc.get_inquiry("inq_SyntheticA1b2C3d4")
    assert (identity.check, identity.status, identity.provider) == ("identity", "pass", "persona")
    checks = await kyc.get_inquiry_checks("inq_SyntheticA1b2C3d4")
    assert [(c.check, c.status) for c in checks] == [("identity", "pass"), ("tax_id", "pass")]
    # Nothing from the vendor body (names) leaks into the result.
    assert "Synthetic" not in repr(checks)


@pytest.mark.parametrize(
    ("status", "expected"),
    [("needs_review", "review"), ("declined", "fail"), ("failed", "fail"), ("expired", "error")],
)
@respx.mock
async def test_persona_status_mapping(make_client: MakeClient, status: str, expected: str) -> None:
    body = {"data": {"id": "inq_1", "attributes": {"status": status}}}
    respx.get("https://persona.test/api/v1/inquiries/inq_1").mock(
        return_value=httpx.Response(200, json=body)
    )
    result = await _persona(make_client).get_inquiry("inq_1")
    assert result.status == expected
    assert result.error_code == ("inquiry_expired" if status == "expired" else None)


@pytest.mark.parametrize("status", ["created", "pending"])
@respx.mock
async def test_persona_in_flight_is_not_final(make_client: MakeClient, status: str) -> None:
    body = {"data": {"id": "inq_1", "attributes": {"status": status}}}
    respx.get("https://persona.test/api/v1/inquiries/inq_1").mock(
        return_value=httpx.Response(200, json=body)
    )
    with pytest.raises(NotFinalError):
        await _persona(make_client).get_inquiry("inq_1")


@respx.mock
async def test_persona_bad_shapes(make_client: MakeClient) -> None:
    respx.post("https://persona.test/api/v1/inquiries").mock(
        return_value=httpx.Response(201, json={"data": {}})
    )
    respx.get("https://persona.test/api/v1/inquiries/inq_1").mock(
        return_value=httpx.Response(200, text="<html>")
    )
    kyc = _persona(make_client)
    with pytest.raises(VendorResponseInvalidError):
        await kyc.create_inquiry(CASE, TENANT)
    with pytest.raises(VendorResponseInvalidError):
        await kyc.get_inquiry("inq_1")


async def test_persona_webhook_verify_and_parse(make_client: MakeClient, fx: Any) -> None:
    kyc = _persona(make_client)
    body = fx.raw("persona_webhook_inquiry_approved.json")
    headers = {"Persona-Signature": persona_sign("s", int(time.time()), body)}
    assert await kyc.verify_webhook(headers, body)
    assert not await kyc.verify_webhook({"Persona-Signature": "t=1,v1=00"}, body)
    event = kyc.parse_webhook(body)
    assert (event.vendor_event_id, event.event_name, event.inquiry_id, event.status) == (
        "evt_SyntheticEvt001",
        "inquiry.approved",
        "inq_SyntheticA1b2C3d4",
        "approved",
    )
    with pytest.raises(VendorResponseInvalidError):
        kyc.parse_webhook(b'{"data": {}}')


# ---------------------------------------------------------------- OpenSanctions
def _sanctions(make_client: MakeClient) -> OpenSanctionsScreening:
    return OpenSanctionsScreening(make_client("opensanctions", "https://os.test"))


@respx.mock
async def test_opensanctions_hit_contract(make_client: MakeClient, fx: Any) -> None:
    route = respx.post("https://os.test/match/default").mock(
        return_value=httpx.Response(200, json=fx.json("opensanctions_match_hit.json"))
    )
    subject = ScreeningSubject(entity_type="company", name="Volkov Trading LLC", country="US")
    result = await _sanctions(make_client).screen(subject)
    sent = route.calls.last.request
    assert sent.url.params["algorithm"] == "logic-v1"
    assert json.loads(sent.content) == {
        "queries": {
            "q": {
                "schema": "Company",
                "properties": {"name": ["Volkov Trading LLC"], "jurisdiction": ["us"]},
            }
        }
    }
    assert (result.status, result.match_score, result.secondary_attribute_match) == (
        "review",
        0.97,
        True,
    )
    assert "Volkov" not in result.model_dump_json()  # no matched-entity names


@respx.mock
async def test_opensanctions_clear(make_client: MakeClient, fx: Any) -> None:
    respx.post("https://os.test/match/default").mock(
        return_value=httpx.Response(200, json=fx.json("opensanctions_match_clear.json"))
    )
    subject = ScreeningSubject(entity_type="person", name="Maya Example", birth_date="1990-01-01")
    result = await _sanctions(make_client).screen(subject)
    assert (result.status, result.match_score, result.secondary_attribute_match) == (
        "pass",
        0.0,
        None,
    )


@respx.mock
async def test_opensanctions_malformed(make_client: MakeClient) -> None:
    respx.post("https://os.test/match/default").mock(
        return_value=httpx.Response(200, json={"responses": {"q": {"results": [{"x": 1}]}}})
    )
    with pytest.raises(VendorResponseInvalidError):
        await _sanctions(make_client).screen(ScreeningSubject(entity_type="person", name="A"))


@pytest.mark.parametrize(
    ("features", "has_secondary_input", "expected"),
    [
        ({"country_match": 1.0}, True, True),
        ({"dob_year_match": 1.0, "country_mismatch": 1.0}, True, False),
        ({"name_literal_match": 1.0}, True, False),
        ({"country_match": 1.0}, False, False),
        ({"country_match": "n/a"}, True, False),
        (None, True, False),
    ],
)
def test_secondary_attribute_match_is_conservative(
    features: object, has_secondary_input: bool, expected: bool
) -> None:
    subject = ScreeningSubject(
        entity_type="person", name="A B", country="US" if has_secondary_input else None
    )
    assert secondary_attribute_match(subject, features) is expected


def test_screening_subject_repr_hides_pii() -> None:
    s = ScreeningSubject(entity_type="person", name="Synthetic Name", birth_date="1990-01-01")
    assert "Synthetic Name" not in repr(s)
    assert "1990" not in repr(s)


# ---------------------------------------------------------------- Middesk
@respx.mock
async def test_middesk_contract(make_client: MakeClient, fx: Any) -> None:
    route = respx.post("https://mid.test/v1/businesses").mock(
        return_value=httpx.Response(201, json=fx.json("middesk_business_created.json"))
    )
    biz = "b1a2c3d4-0000-4000-8000-000000000001"
    get = respx.get(f"https://mid.test/v1/businesses/{biz}")
    kyb = MiddeskKyb(make_client("middesk", "https://mid.test"))
    subject = KybSubject(
        external_id=CASE,
        legal_name="Synthetic Candle Co LLC",
        tin="000000001",
        address_line1="1 Test St",
        city="Austin",
        state="TX",
        postal_code="78701",
    )
    ref = await kyb.verify(subject)
    body = json.loads(route.calls.last.request.content)
    assert body["tin"] == {"tin": "000000001"}
    assert body["addresses"][0]["state"] == "TX"
    assert "Idempotency-Key" in route.calls.last.request.headers
    assert (ref.id, ref.status) == (biz, "open")
    for vendor_status, expected in [
        ("approved", "pass"),
        ("rejected", "fail"),
        ("in_review", "review"),
    ]:
        get.mock(return_value=httpx.Response(200, json={"id": biz, "status": vendor_status}))
        assert (await kyb.get_result(biz)).status == expected
    get.mock(return_value=httpx.Response(200, json={"id": biz, "status": "pending"}))
    with pytest.raises(NotFinalError):
        await kyb.get_result(biz)
    get.mock(return_value=httpx.Response(200, json={"id": biz}))
    with pytest.raises(VendorResponseInvalidError):
        await kyb.get_result(biz)


# ---------------------------------------------------------------- PayPal
def _paypal(make_client: MakeClient, scheme: str = "paypal") -> PayPalPayments:
    client = make_client("paypal", "https://pp.test")
    pp = PayPalPayments(
        client,
        client_id="cid",
        client_secret="csecret",
        webhook_scheme=scheme,  # type: ignore[arg-type]
        webhook_id="WH-ID",
    )
    client.set_auth_headers(pp.auth_headers)
    return pp


@respx.mock
async def test_paypal_create_order_contract(make_client: MakeClient, fx: Any) -> None:
    token = respx.post("https://pp.test/v1/oauth2/token").mock(
        return_value=httpx.Response(200, json=fx.json("paypal_token.json"))
    )
    orders = respx.post("https://pp.test/v2/checkout/orders").mock(
        return_value=httpx.Response(201, json=fx.json("paypal_order_created.json"))
    )
    pp = _paypal(make_client)
    art = await pp.create_test_order(CASE, 1234, "USD")
    await pp.create_test_order(CASE, 1234, "USD")
    assert token.call_count == 1  # token cached
    assert token.calls.last.request.headers["Authorization"].startswith("Basic ")
    sent = orders.calls.last.request
    assert sent.headers["Authorization"] == "Bearer A21AASyntheticToken"
    assert orders.calls[0].request.headers["PayPal-Request-Id"] == sent.headers["PayPal-Request-Id"]
    unit = json.loads(sent.content)["purchase_units"][0]
    assert unit["amount"] == {"currency_code": "USD", "value": "12.34"}
    assert unit["custom_id"] == CASE
    assert art.order_id == "5O190127TN364715T"
    assert art.approve_url == "https://www.sandbox.paypal.com/checkoutnow?token=5O190127TN364715T"


def _pp_headers(sent: datetime) -> dict[str, str]:
    return {
        "PAYPAL-AUTH-ALGO": "SHA256withRSA",
        "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/v1/notifications/certs/CERT-synthetic",
        "PAYPAL-TRANSMISSION-ID": "69cd13f0-d67a-11e5-baa3-778b53f4ae55",
        "PAYPAL-TRANSMISSION-SIG": "c2lnbmF0dXJl",
        "PAYPAL-TRANSMISSION-TIME": sent.isoformat().replace("+00:00", "Z"),
    }


@respx.mock
async def test_paypal_verify_webhook_postback(make_client: MakeClient, fx: Any) -> None:
    respx.post("https://pp.test/v1/oauth2/token").mock(
        return_value=httpx.Response(200, json=fx.json("paypal_token.json"))
    )
    verify = respx.post("https://pp.test/v1/notifications/verify-webhook-signature")
    body = fx.raw("paypal_webhook_capture_completed.json")
    pp = _paypal(make_client)
    now = datetime.now(UTC)

    verify.mock(return_value=httpx.Response(200, json={"verification_status": "SUCCESS"}))
    assert await pp.verify_webhook(_pp_headers(now), body)
    sent = json.loads(verify.calls.last.request.content)
    assert sent["webhook_id"] == "WH-ID"
    assert sent["webhook_event"]["id"].startswith("WH-")

    verify.mock(return_value=httpx.Response(200, json={"verification_status": "FAILURE"}))
    assert not await pp.verify_webhook(_pp_headers(now), body)
    verify.mock(return_value=httpx.Response(400))
    assert not await pp.verify_webhook(_pp_headers(now), body)

    calls = verify.call_count
    assert not await pp.verify_webhook(_pp_headers(now - timedelta(minutes=6)), body)  # stale
    assert not await pp.verify_webhook({}, body)  # missing headers
    assert not await pp.verify_webhook(_pp_headers(now), b"not json")
    assert verify.call_count == calls  # rejected locally, before any postback


def test_paypal_parse_webhooks(fx: Any) -> None:
    cap = parse_paypal_webhook(fx.raw("paypal_webhook_capture_completed.json"))
    assert (cap.order_id, cap.completed, cap.amount_minor, cap.currency) == (
        "5O190127TN364715T",
        True,
        1234,
        "USD",
    )
    appr = parse_paypal_webhook(fx.raw("paypal_webhook_order_approved.json"))
    assert (appr.order_id, appr.completed, appr.event_type) == (
        "5O190127TN364715T",
        False,
        "CHECKOUT.ORDER.APPROVED",
    )
    assert "example.com" not in cap.model_dump_json() + appr.model_dump_json()
    with pytest.raises(VendorResponseInvalidError):
        parse_paypal_webhook(
            b'{"id": "x", "event_type": "PAYMENT.CAPTURE.COMPLETED", "resource": {}}'
        )


@pytest.mark.parametrize(
    ("minor", "cur", "text"), [(1234, "USD", "12.34"), (5, "CAD", "0.05"), (500, "JPY", "500")]
)
def test_money_conversion_roundtrip(minor: int, cur: str, text: str) -> None:
    assert minor_to_decimal(minor, cur) == text
    assert decimal_to_minor(text, cur) == minor
