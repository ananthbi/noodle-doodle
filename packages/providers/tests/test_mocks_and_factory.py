from __future__ import annotations

import json
import time

import pytest
from pydantic import SecretStr, ValidationError

from onboardkit_providers import (
    KybProvider,
    KycProvider,
    PaymentsProvider,
    ProviderConfigError,
    ProviderSettings,
    SanctionsProvider,
    assess_web_presence,
    build_providers,
)
from onboardkit_providers.errors import (
    NotFinalError,
    VendorResponseInvalidError,
    VendorUnavailableError,
)
from onboardkit_providers.factory import PersonaWebhookOnlyKyc, UnconfiguredKyb
from onboardkit_providers.mocks import MockKyb, MockKyc, MockPayments, MockSanctions
from onboardkit_providers.models import KybSubject, ScreeningSubject
from onboardkit_providers.settings import DEV_MOCK_WEBHOOK_SECRET
from onboardkit_providers.signing import (
    persona_sign,
    standard_webhooks_headers,
    standard_webhooks_verify,
)


def test_in_process_mocks_selected_without_mock_url() -> None:
    p = build_providers(ProviderSettings(env="test"))
    assert isinstance(p.kyc, MockKyc)
    assert isinstance(p.sanctions, MockSanctions)
    assert isinstance(p.kyb, MockKyb)
    assert isinstance(p.payments, MockPayments)
    for impl, proto in [
        (p.kyc, KycProvider),
        (p.sanctions, SanctionsProvider),
        (p.kyb, KybProvider),
        (p.payments, PaymentsProvider),
    ]:
        assert isinstance(impl, proto)


async def test_in_process_kyc_is_deterministic() -> None:
    kyc = MockKyc(DEV_MOCK_WEBHOOK_SECRET)
    a = await kyc.create_inquiry("case_1", "ten_default")
    b = await kyc.create_inquiry("case_1", "ten_default")
    assert a == b
    with pytest.raises(NotFinalError):
        await kyc.get_inquiry(a.id)
    kyc.complete(a.id, "needs_review")
    assert (await kyc.get_inquiry(a.id)).status == "review"
    assert [c.status for c in await kyc.get_inquiry_checks(a.id)] == ["review", "pass"]
    body = json.dumps(
        {
            "data": {
                "id": "evt_1",
                "attributes": {"name": "inquiry.approved", "payload": {"data": {"id": a.id}}},
            }
        }
    ).encode()
    import time

    headers = {"Persona-Signature": persona_sign(DEV_MOCK_WEBHOOK_SECRET, int(time.time()), body)}
    assert await kyc.verify_webhook(headers, body)
    assert kyc.parse_webhook(body).inquiry_id == a.id


async def test_in_process_sanctions_kyb_payments() -> None:
    strong = await MockSanctions().screen(
        ScreeningSubject(entity_type="company", name="VOLKOV Trading")
    )
    assert (strong.match_score, strong.secondary_attribute_match) == (0.97, True)
    clear = await MockSanctions().screen(
        ScreeningSubject(entity_type="company", name="Rosa's Tacos")
    )
    assert (clear.status, clear.match_score) == ("pass", 0.0)

    kyb = MockKyb()
    ref = await kyb.verify(KybSubject(external_id="case_1", legal_name="Rejected Synthetic Inc"))
    assert (await kyb.get_result(ref.id)).status == "fail"
    with pytest.raises(NotFinalError):
        await kyb.get_result("biz_unknown")

    pay = MockPayments(DEV_MOCK_WEBHOOK_SECRET)
    art = await pay.create_test_order("case_1", 100, "CAD")
    assert art.approve_url.endswith(f"checkoutnow?token={art.order_id}")
    event = {
        "id": "WH-1",
        "event_type": "PAYMENT.CAPTURE.COMPLETED",
        "resource": {
            "amount": {"currency_code": "CAD", "value": "1.00"},
            "supplementary_data": {"related_ids": {"order_id": art.order_id}},
        },
    }
    body = json.dumps(event).encode()
    assert await pay.verify_webhook(
        standard_webhooks_headers(DEV_MOCK_WEBHOOK_SECRET, "WH-1", body), body
    )
    assert pay.parse_webhook(body).completed


def test_sandbox_mode_requires_keys() -> None:
    with pytest.raises(ProviderConfigError, match="PERSONA_API_KEY"):
        build_providers(ProviderSettings(env="sandbox", vendor_mode="sandbox"))


async def test_sandbox_mode_builds_with_keys_and_optional_middesk() -> None:
    s = ProviderSettings(
        env="sandbox",
        vendor_mode="sandbox",
        persona_api_key=SecretStr("k"),
        persona_inquiry_template_id="itmpl_x",
        persona_webhook_secret=SecretStr("s"),
        opensanctions_api_key=SecretStr("k"),
        paypal_client_id=SecretStr("id"),
        paypal_client_secret=SecretStr("secret"),
        paypal_webhook_id="WH",
    )
    p = build_providers(s)
    assert p.mode == "sandbox"
    assert isinstance(p.kyb, UnconfiguredKyb)
    with pytest.raises(VendorUnavailableError):
        await p.kyb.verify(KybSubject(external_id="c", legal_name="X"))
    with pytest.raises(VendorUnavailableError):
        await p.kyb.get_result("b")
    await p.aclose()
    with_mid = build_providers(s.model_copy(update={"middesk_api_key": SecretStr("m")}))
    assert with_mid.kyb.name == "middesk"
    assert not isinstance(with_mid.kyb, UnconfiguredKyb)
    await with_mid.aclose()


def test_settings_guards() -> None:
    with pytest.raises(ValidationError):
        ProviderSettings(env="prod", vendor_mode="mock")
    with pytest.raises(ValueError, match="MOCK_WEBHOOK_SECRET"):
        ProviderSettings(env="sandbox", vendor_mode="mock").mock_secret()
    assert (
        ProviderSettings(env="sandbox", mock_webhook_secret=SecretStr("whsec_x")).mock_secret()
        == "whsec_x"
    )


@pytest.mark.parametrize(
    ("status", "text", "blocked", "expected"),
    [
        (200, "x" * 40, None, "pass"),
        (200, "short", None, "warn"),
        (404, "x" * 100, None, "warn"),
        (None, "", "private_address", "warn"),
        (200, "x" * 100, "content_type_not_allowed", "warn"),
    ],
)
def test_web_presence(status: int | None, text: str, blocked: str | None, expected: str) -> None:
    result = assess_web_presence(status, text, blocked)
    assert (result.check, result.status, result.provider) == ("web_presence", expected, "fetcher")


_SANDBOX_KEYS = {
    "persona_api_key": SecretStr("k"),
    "persona_inquiry_template_id": "itmpl_x",
    "persona_webhook_secret": SecretStr("s"),
    "opensanctions_api_key": SecretStr("k"),
    "paypal_client_id": SecretStr("id"),
    "paypal_client_secret": SecretStr("secret"),
    "paypal_webhook_id": "WH",
}


def _sandbox(*keys: str) -> ProviderSettings:
    return ProviderSettings(
        env="sandbox",
        vendor_mode="sandbox",
        **{k: _SANDBOX_KEYS[k] for k in keys},  # type: ignore[arg-type]
    )


async def _refused(call: object) -> None:
    with pytest.raises(ProviderConfigError, match="not provisioned"):
        await call  # type: ignore[misc]


async def test_sandbox_api_needs_only_webhook_credentials() -> None:
    """D4: the api verifies Persona/PayPal webhooks; no Persona API or sanctions key needed."""
    s = _sandbox(
        "persona_webhook_secret", "paypal_client_id", "paypal_client_secret", "paypal_webhook_id"
    )
    p = build_providers(s, needs={"kyc_webhooks", "payments_webhooks"})
    assert isinstance(p.kyc, PersonaWebhookOnlyKyc)
    ts = int(time.time())
    body = b'{"data":{}}'
    signed = {"Persona-Signature": persona_sign("s", ts, body)}
    assert await p.kyc.verify_webhook(signed, body)
    assert not await p.kyc.verify_webhook({"Persona-Signature": persona_sign("x", ts, body)}, body)
    with pytest.raises(VendorResponseInvalidError):
        p.kyc.parse_webhook(body)
    await _refused(p.kyc.create_inquiry("c", "t"))
    await _refused(p.kyc.get_inquiry("i"))
    await _refused(p.kyc.get_inquiry_checks("i"))
    await _refused(p.sanctions.screen(ScreeningSubject(entity_type="company", name="X")))
    await _refused(p.kyb.verify(KybSubject(external_id="c", legal_name="X")))
    await _refused(p.kyb.get_result("b"))
    assert p.payments.name == "paypal"
    await p.aclose()
    with pytest.raises(ProviderConfigError, match="PAYPAL_WEBHOOK_ID"):
        build_providers(_sandbox("persona_webhook_secret"), needs={"payments_webhooks"})
    with pytest.raises(ProviderConfigError, match="PERSONA_WEBHOOK_SECRET"):
        build_providers(_sandbox(), needs={"kyc_webhooks"})


async def test_sandbox_worker_needs_only_persona_api_and_paypal_client() -> None:
    s = _sandbox(
        "persona_api_key", "persona_inquiry_template_id", "paypal_client_id", "paypal_client_secret"
    )
    p = build_providers(s, needs={"kyc", "payments"})
    assert p.kyc.name == "persona"
    assert not isinstance(p.kyc, PersonaWebhookOnlyKyc)
    # No webhook secret was provisioned: nothing verifies, not even an empty-key signature.
    ts = int(time.time())
    assert not await p.kyc.verify_webhook({"Persona-Signature": persona_sign("", ts, b"{}")}, b"{}")
    await _refused(p.sanctions.screen(ScreeningSubject(entity_type="company", name="X")))
    await p.aclose()
    with pytest.raises(ProviderConfigError, match="PERSONA_INQUIRY_TEMPLATE_ID"):
        build_providers(_sandbox("persona_api_key"), needs={"kyc"})
    with pytest.raises(ProviderConfigError, match="PAYPAL_CLIENT_ID"):
        build_providers(_sandbox(), needs={"payments"})


async def test_sandbox_vault_needs_only_sanctions_key() -> None:
    p = build_providers(_sandbox("opensanctions_api_key"), needs={"sanctions", "kyb"})
    assert p.sanctions.name == "opensanctions"
    assert isinstance(p.kyb, UnconfiguredKyb)
    await _refused(p.kyc.verify_webhook({}, b"{}"))
    with pytest.raises(ProviderConfigError, match="not provisioned"):
        p.kyc.parse_webhook(b"{}")
    await _refused(p.payments.create_test_order("c", 100, "USD"))
    await _refused(p.payments.verify_webhook({}, b"{}"))
    with pytest.raises(ProviderConfigError, match="not provisioned"):
        p.payments.parse_webhook(b"{}")
    await p.aclose()
    with pytest.raises(ProviderConfigError, match="unknown provider capabilities"):
        build_providers(_sandbox(), needs={"telepathy"})  # type: ignore[arg-type]


def test_empty_webhook_secret_never_verifies() -> None:
    body = b"{}"
    headers = standard_webhooks_headers("", "WH-1", body)
    assert not standard_webhooks_verify("", headers, body)
