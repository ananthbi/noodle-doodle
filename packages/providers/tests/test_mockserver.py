"""The real HTTP adapters (via build_providers, mock mode) against the mock vendor server, including
signed webhooks delivered to a fake api and verified by the same providers the api will use."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
import pytest

from onboardkit_providers import Providers, ProviderSettings, build_providers
from onboardkit_providers.errors import NotFinalError
from onboardkit_providers.mockserver import MockServerSettings, create_app
from onboardkit_providers.models import KybSubject, ScreeningSubject

CASE = "case_0190f5b2-7c1e-7a00-8000-000000000002"


@dataclass
class FakeApi:
    received: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.received.append(request)
        return httpx.Response(200, json={"status": "accepted"})


@dataclass
class Harness:
    providers: Providers
    browser: httpx.AsyncClient
    api: FakeApi


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    api = FakeApi()
    app = create_app(
        MockServerSettings(
            env="test",
            mock_vendor_public_url="http://mock.public",
            api_webhook_url="http://api.test/v1/webhooks",
        ),
        webhook_transport=httpx.MockTransport(api.handler),
    )
    transport = httpx.ASGITransport(app=app)
    settings = ProviderSettings(
        env="test",
        vendor_mode="mock",
        mock_vendor_url="http://mock.internal",
        mock_vendor_public_url="http://mock.public",
    )
    providers = build_providers(settings, transport=transport)
    async with httpx.AsyncClient(transport=transport, base_url="http://mock.public") as browser:
        yield Harness(providers, browser, api)
    await providers.aclose()


def _path(url: str) -> str:
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


async def test_kyc_hosted_flow_fires_verifiable_persona_webhook(harness: Harness) -> None:
    kyc = harness.providers.kyc
    ref = await kyc.create_inquiry(CASE, "ten_default")
    assert ref.hosted_url.startswith("http://mock.public/persona/verify?inquiry-id=inq_")
    again = await kyc.create_inquiry(CASE, "ten_default")
    assert again.id == ref.id  # idempotency key honoured by the mock vendor
    with pytest.raises(NotFinalError):
        await kyc.get_inquiry(ref.id)

    page = await harness.browser.get(_path(ref.hosted_url))
    assert page.status_code == 200
    assert "outcome=approved" in page.text
    done = await harness.browser.get(f"/persona/verify/{ref.id}/complete?outcome=approved")
    assert done.status_code == 200

    [webhook] = harness.api.received
    assert webhook.url.path == "/v1/webhooks/persona"
    assert await kyc.verify_webhook(dict(webhook.headers), webhook.content)
    assert not await kyc.verify_webhook(dict(webhook.headers), webhook.content + b" ")
    event = kyc.parse_webhook(webhook.content)
    assert (event.event_name, event.inquiry_id) == ("inquiry.approved", ref.id)
    checks = await kyc.get_inquiry_checks(ref.id)
    assert [(c.check, c.status) for c in checks] == [("identity", "pass"), ("tax_id", "pass")]


async def test_kyc_decline_outcome(harness: Harness) -> None:
    ref = await harness.providers.kyc.create_inquiry("case_x", "ten_default")
    await harness.browser.get(f"/persona/verify/{ref.id}/complete?outcome=declined")
    checks = await harness.providers.kyc.get_inquiry_checks(ref.id)
    assert [c.status for c in checks] == ["fail", "fail"]


@pytest.mark.parametrize(
    ("name", "status", "score", "secondary"),
    [
        ("Volkov Trading LLC", "review", 0.97, True),
        ("volkov   TRADING", "review", 0.97, True),
        ("Volkov Candles", "review", 0.74, False),
        ("Maya's Slow Burn", "pass", 0.0, None),
    ],
)
async def test_sanctions_triggers(
    harness: Harness, name: str, status: str, score: float, secondary: bool | None
) -> None:
    subject = ScreeningSubject(entity_type="company", name=name, country="US")
    result = await harness.providers.sanctions.screen(subject)
    assert (result.status, result.match_score, result.secondary_attribute_match) == (
        status,
        score,
        secondary,
    )


async def test_kyb_triggers(harness: Harness) -> None:
    kyb = harness.providers.kyb
    ok = await kyb.verify(KybSubject(external_id="case_a", legal_name="Synthetic Candles LLC"))
    shell = await kyb.verify(KybSubject(external_id="case_b", legal_name="Shell Synthetic LLC"))
    assert (await kyb.get_result(ok.id)).status == "pass"
    assert (await kyb.get_result(shell.id)).status == "review"


async def test_paypal_approve_fires_verifiable_standard_webhook(harness: Harness) -> None:
    payments = harness.providers.payments
    art = await payments.create_test_order(CASE, 100, "USD")
    assert art.approve_url == f"http://mock.public/paypal/checkoutnow?token={art.order_id}"
    assert (await payments.create_test_order(CASE, 100, "USD")).order_id == art.order_id

    checkout = await harness.browser.get(_path(art.approve_url))
    assert checkout.status_code == 200
    assert "1.00 USD" in checkout.text
    await harness.browser.get(f"/paypal/checkoutnow/{art.order_id}/approve")
    await harness.browser.get(f"/paypal/checkoutnow/{art.order_id}/approve")  # double click

    [webhook] = harness.api.received  # one webhook despite two approvals
    assert webhook.url.path == "/v1/webhooks/paypal"
    assert {"webhook-id", "webhook-timestamp", "webhook-signature"} <= set(webhook.headers)
    assert await payments.verify_webhook(dict(webhook.headers), webhook.content)
    assert not await payments.verify_webhook(dict(webhook.headers), webhook.content[:-1] + b"]")
    event = payments.parse_webhook(webhook.content)
    assert (event.order_id, event.completed, event.amount_minor, event.currency) == (
        art.order_id,
        True,
        100,
        "USD",
    )


async def test_webhook_delivery_retries_on_5xx() -> None:
    attempts: list[int] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(503 if len(attempts) < 2 else 200)

    app = create_app(
        MockServerSettings(env="test", api_webhook_url="http://api.test/v1/webhooks"),
        webhook_transport=httpx.MockTransport(flaky),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as c:
        token = (
            await c.post("/paypal/v1/oauth2/token", headers={"Authorization": "Basic eDp5"})
        ).json()
        order = await c.post(
            "/paypal/v2/checkout/orders",
            headers={"Authorization": f"Bearer {token['access_token']}"},
            json={
                "purchase_units": [
                    {"custom_id": "c", "amount": {"currency_code": "USD", "value": "1.00"}}
                ]
            },
        )
        await c.get(f"/paypal/checkoutnow/{order.json()['id']}/approve")
        deliveries = (await c.get("/_mock/deliveries")).json()
    assert len(attempts) == 2
    assert deliveries == [
        {
            "vendor": "paypal",
            "event_type": "PAYMENT.CAPTURE.COMPLETED",
            "status_code": 200,
            "attempts": 2,
        }
    ]


async def test_mock_vendor_endpoints_require_credentials() -> None:
    app = create_app(MockServerSettings(env="test"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as c:
        assert (await c.get("/healthz")).json() == {"status": "ok"}
        assert (await c.post("/persona/api/v1/inquiries", json={})).status_code == 401
        assert (await c.post("/opensanctions/match/default", json={})).status_code == 401
        assert (await c.post("/paypal/v2/checkout/orders", json={})).status_code == 401
        assert (await c.get("/persona/verify?inquiry-id=inq_nope")).status_code == 404
        assert (await c.get("/paypal/checkoutnow?token=NOPE")).status_code == 404


def test_mockserver_refuses_prod() -> None:
    with pytest.raises(RuntimeError, match="prod"):
        create_app(MockServerSettings(env="prod"))
