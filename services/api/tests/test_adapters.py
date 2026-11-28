"""Boundary adapters: vault client, DBOS workflow gateway, provider webhook sources."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest
import respx

from onboardkit_api.vault_client import HttpVaultClient, VaultUnavailableError
from onboardkit_api.webhooks import KycWebhookSource, PaymentsWebhookSource, WebhookParseError
from onboardkit_api.workflows import DbosWorkflowGateway, WorkflowUnavailableError
from onboardkit_core.auth import verify_internal_token
from onboardkit_core.constants import (
    ONBOARDING_QUEUE,
    ONBOARDING_WORKFLOW,
    TOPIC_KYC_UPDATED,
    workflow_id_for_case,
)
from onboardkit_core.ids import new_id
from onboardkit_providers.mocks import MockKyc, MockPayments
from onboardkit_providers.settings import DEV_MOCK_WEBHOOK_SECRET
from onboardkit_providers.signing import persona_sign

SECRET = "i" * 40


@respx.mock
async def test_vault_tokenize_sends_internal_token_and_returns_token() -> None:
    token = new_id("tok")
    route = respx.post("http://vault.test/internal/v1/tokens").mock(
        return_value=httpx.Response(200, json={"token": token})
    )
    client = HttpVaultClient("http://vault.test/", SECRET)
    assert await client.tokenize("ten_default", new_id("mrc"), "email", "m@example.test") == token
    sent = route.calls.last.request
    bearer = sent.headers["authorization"].removeprefix("Bearer ")
    principal = verify_internal_token(SECRET, bearer, audience="vault", allowed_callers=["api"])
    assert principal.service == "api"
    assert json.loads(sent.content)["field"] == "email"
    await client.aclose()


@respx.mock
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(200, json={"token": "not-a-token"}),
        httpx.Response(200, content=b"not json"),
    ],
)
async def test_vault_failures_map_to_unavailable(response: httpx.Response) -> None:
    respx.post("http://vault.test/internal/v1/tokens").mock(return_value=response)
    client = HttpVaultClient("http://vault.test", SECRET)
    with pytest.raises(VaultUnavailableError):
        await client.tokenize("ten_default", new_id("mrc"), "email", "x@example.test")
    await client.aclose()


class FakeDbosClient:
    def __init__(self, fail: bool = False) -> None:
        self.enqueued: list[tuple[dict[str, Any], tuple[Any, ...]]] = []
        self.sent: list[tuple[Any, ...]] = []
        self.fail = fail

    async def enqueue_async(self, options: dict[str, Any], *args: Any) -> None:
        if self.fail:
            raise ConnectionError("db down")
        self.enqueued.append((options, args))

    async def send_async(self, *args: Any) -> None:
        if self.fail:
            raise ConnectionError("db down")
        self.sent.append(args)


async def test_dbos_gateway_uses_shared_names_and_ids_only() -> None:
    gw = DbosWorkflowGateway("postgresql+asyncpg://u@h/onboardkit_dbos_sys")
    fake = FakeDbosClient()
    gw._client = fake
    case_id = new_id("case")
    await gw.start_onboarding(case_id, "ten_default")
    options, args = fake.enqueued[0]
    assert options["workflow_name"] == ONBOARDING_WORKFLOW
    assert options["queue_name"] == ONBOARDING_QUEUE
    assert options["workflow_id"] == workflow_id_for_case(case_id)
    assert options["workflow_id_reuse_policy"] == "return-existing"
    assert args == (case_id, "ten_default")
    await gw.send(case_id, "merchant.message", {"message_id": "msg_1"}, "msg:msg_1")
    assert fake.sent[0] == (
        workflow_id_for_case(case_id),
        {"message_id": "msg_1"},
        "merchant.message",
        "msg:msg_1",
    )


async def test_dbos_gateway_failures_are_unavailable() -> None:
    gw = DbosWorkflowGateway("postgresql://u@h/x")
    gw._client = FakeDbosClient(fail=True)
    with pytest.raises(WorkflowUnavailableError):
        await gw.start_onboarding(new_id("case"), "ten_default")
    with pytest.raises(WorkflowUnavailableError):
        await gw.send(new_id("case"), "t.x", {}, "k")


async def test_kyc_webhook_source_with_mock_persona_signature() -> None:
    source = KycWebhookSource(MockKyc(DEV_MOCK_WEBHOOK_SECRET), "persona", mock_refs=True)
    body = json.dumps(
        {
            "data": {
                "id": "evt_persona_1",
                "attributes": {
                    "name": "inquiry.completed",
                    "payload": {"data": {"id": "inq_123", "attributes": {"status": "completed"}}},
                },
            }
        }
    ).encode()
    headers = {"Persona-Signature": persona_sign(DEV_MOCK_WEBHOOK_SECRET, int(time.time()), body)}
    assert await source.verify(headers, body)
    assert not await source.verify({"Persona-Signature": "t=1,v1=00"}, body)
    facts = source.extract(body)
    assert facts.topic == TOPIC_KYC_UPDATED
    assert facts.vendor_ref == "inq_123"
    assert facts.signal_payload["status"] == "completed"
    assert source.ref_providers == ("persona", "mock")
    # Outside mock mode a reference recorded by the mock provider must not resolve.
    assert KycWebhookSource(MockKyc(DEV_MOCK_WEBHOOK_SECRET), "persona").ref_providers == (
        "persona",
    )
    with pytest.raises(WebhookParseError):
        source.extract(b"{}")


def test_payments_source_parse_errors() -> None:
    source = PaymentsWebhookSource(MockPayments(DEV_MOCK_WEBHOOK_SECRET), "paypal")
    with pytest.raises(WebhookParseError):
        source.extract(b'{"id": "x"}')
