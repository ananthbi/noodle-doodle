"""Happy-path and state-machine behaviour of the merchant endpoints (with in-memory fakes)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from onboardkit_api.deps import Deps
from onboardkit_api.store import CheckRecord, DecisionRecord
from onboardkit_api.testing import FakeBus, FakeVault, FakeWorkflows, MemoryStore, bearer, idem
from onboardkit_core.auth import verify_session_token
from onboardkit_core.constants import TOPIC_MERCHANT_CONFIRMED, TOPIC_MERCHANT_MESSAGE
from onboardkit_core.ids import is_valid_id

NewSession = Callable[[], Awaitable[dict[str, Any]]]


def store(deps: Deps) -> MemoryStore:
    assert isinstance(deps.store, MemoryStore)
    return deps.store


async def test_create_session_contract(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    assert set(s) == {
        "case_id", "merchant_id", "session_token", "token_type", "expires_at", "event_cursor",
    }  # fmt: skip
    assert is_valid_id("case", s["case_id"])
    assert is_valid_id("mrc", s["merchant_id"])
    assert s["token_type"] == "Bearer"
    assert s["event_cursor"] == "1"
    assert s["expires_at"].endswith("Z")
    principal = verify_session_token(deps.settings.secret("session_jwt_secret"), s["session_token"])
    assert principal.case_id == s["case_id"]
    assert principal.tenant_id == "ten_default"
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    assert workflows.started == [(s["case_id"], "ten_default")]
    bus = deps.bus
    assert isinstance(bus, FakeBus)
    assert [e.type for e in bus.published] == ["case.created"]
    chain = store(deps).state.audit["ten_default"]
    assert [row[0].action for row in chain] == ["case.created"]


async def test_session_body_is_optional_but_validated(client: httpx.AsyncClient) -> None:
    ok = await client.post("/v1/sessions", headers=idem(), json={"locale": "en-CA"})
    assert ok.status_code == 201
    bad = await client.post("/v1/sessions", headers=idem(), json={"tenant_id": "ten_default"})
    assert bad.status_code == 422
    assert bad.json()["code"] == "validation_failed"
    assert bad.json()["errors"][0]["pointer"] == "/tenant_id"


async def test_message_accepted_and_signalled(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    resp = await client.post(
        f"/v1/cases/{s['case_id']}/messages",
        headers={**bearer(s["session_token"]), **idem()},
        json={"text": "I make soy candles and sell on Instagram"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert set(body) == {"message_id", "event_cursor"}
    assert body["event_cursor"] == "1"
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    case_id, topic, payload, key = workflows.sent[-1]
    assert (case_id, topic) == (s["case_id"], TOPIC_MERCHANT_MESSAGE)
    assert payload == {"message_id": body["message_id"]}  # ids only, never the text
    assert key == f"msg:{body['message_id']}"
    stored = store(deps).state.messages[body["message_id"]][2]
    assert stored.role == "merchant"


async def test_message_rejected_outside_chat_states(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    store(deps).set_case(s["case_id"], status="verifying")
    resp = await client.post(
        f"/v1/cases/{s['case_id']}/messages",
        headers={**bearer(s["session_token"]), **idem()},
        json={"text": "hello"},
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "case_state_conflict"


async def test_confirm_with_edits_bumps_revision_and_signals(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    draft = {"business_name": "Slow Burn", "industry_id": "candles", "channels": ["social"]}
    store(deps).set_case(
        s["case_id"], status="awaiting_confirmation", profile=draft, profile_revision=2
    )
    resp = await client.post(
        f"/v1/cases/{s['case_id']}/confirm",
        headers={**bearer(s["session_token"]), **idem()},
        json={"profile_revision": 2, "edits": {"business_name": "Slow Burn Co", "country": "US"}},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json() == {"profile_revision": 3, "event_cursor": "1"}
    case = store(deps).state.cases[s["case_id"]]
    assert case.status == "verifying"
    assert case.profile is not None
    assert case.profile["business_name"] == "Slow Burn Co"
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    _, topic, payload, key = workflows.sent[-1]
    assert topic == TOPIC_MERCHANT_CONFIRMED
    assert payload == {"profile_revision": 3, "edited_fields": ["business_name", "country"]}
    assert key == f"confirm:{s['case_id']}:3"


async def test_confirm_revision_and_state_conflicts(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    headers = bearer(s["session_token"])
    url = f"/v1/cases/{s['case_id']}/confirm"
    early = await client.post(url, headers={**headers, **idem()}, json={"profile_revision": 1})
    assert early.json()["code"] == "case_state_conflict"
    store(deps).set_case(
        s["case_id"],
        status="awaiting_confirmation",
        profile={"channels": [], "country": "US"},
        profile_revision=4,
    )
    stale = await client.post(url, headers={**headers, **idem()}, json={"profile_revision": 3})
    assert stale.status_code == 409
    assert stale.json()["code"] == "profile_revision_conflict"
    no_edit = await client.post(url, headers={**headers, **idem()}, json={"profile_revision": 4})
    assert no_edit.json()["profile_revision"] == 4
    dupes = await client.post(
        url,
        headers={**headers, **idem()},
        json={"profile_revision": 4, "edits": {"channels": ["social", "social"]}},
    )
    assert dupes.status_code == 422


async def test_confirm_without_country_asks_for_it(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    """A missing country is a follow-up question, never a waitlist (it can't be decided)."""
    s = await new_session()
    headers = bearer(s["session_token"])
    url = f"/v1/cases/{s['case_id']}/confirm"
    store(deps).set_case(
        s["case_id"], status="awaiting_confirmation", profile={"channels": []}, profile_revision=1
    )
    missing = await client.post(url, headers={**headers, **idem()}, json={"profile_revision": 1})
    assert missing.status_code == 422
    assert missing.json()["code"] == "validation_failed"
    assert missing.json()["errors"][0]["pointer"] == "/edits/country"
    assert store(deps).state.cases[s["case_id"]].status == "awaiting_confirmation"
    fixed = await client.post(
        url,
        headers={**headers, **idem()},
        json={"profile_revision": 1, "edits": {"country": "US"}},
    )
    assert fixed.status_code == 202, fixed.text


async def test_claim_tokenizes_email_and_claims_in_test_env(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    url = f"/v1/cases/{s['case_id']}/claim"
    resp = await client.post(
        url, headers={**bearer(s["session_token"]), **idem()}, json={"email": "maya@example.test"}
    )
    assert resp.status_code == 202
    assert resp.json() == {"claim_status": "claimed"}
    vault = deps.vault
    assert isinstance(vault, FakeVault)
    assert vault.calls == [("ten_default", s["merchant_id"], "email")]
    merchant_row = store(deps).state.merchants[s["merchant_id"]]
    assert merchant_row["email_token"].startswith("tok_")
    assert "maya@example.test" not in repr(store(deps).state.idem)
    again = await client.post(
        url, headers={**bearer(s["session_token"]), **idem()}, json={"email": "maya@example.test"}
    )
    assert again.json() == {"claim_status": "claimed"}
    assert len(vault.calls) == 1
    view = await client.get(f"/v1/cases/{s['case_id']}", headers=bearer(s["session_token"]))
    assert view.json()["claimed"] is True


async def test_claim_vault_down_is_503_and_rolls_back(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    vault = deps.vault
    assert isinstance(vault, FakeVault)
    vault.fail = True
    resp = await client.post(
        f"/v1/cases/{s['case_id']}/claim",
        headers={**bearer(s["session_token"]), **idem()},
        json={"email": "maya@example.test"},
    )
    assert resp.status_code == 503
    assert resp.json()["code"] == "dependency_unavailable"
    assert "email_token" not in store(deps).state.merchants[s["merchant_id"]]


async def test_get_case_projection_hides_risk_fields(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    mem = store(deps)
    now = datetime.now(UTC)
    mem.set_case(
        s["case_id"],
        status="awaiting_payment",
        profile={"business_name": "Slow Burn", "channels": ["social"], "risk_score": 99},
        profile_revision=1,
        required_checks=["identity", "sanctions"],
        integration={
            "primary": {"id": "payment_links", "name": "Payment links", "effort": "none",
                        "time_to_live": "minutes", "description": "Share a link", "score": 9},
            "alternatives": [],
        },
    )  # fmt: skip
    mem.state.checks.append(
        ("ten_default", s["case_id"], CheckRecord("sanctions", "pass", "https://x.example", now))
    )
    mem.seed_decision(
        "ten_default",
        s["case_id"],
        DecisionRecord("dec_1", "T1_AUTO_APPROVE", "approve.t1", 200000, "USD", [],
                       "1.0.0+abcdefabcdef", now),
    )  # fmt: skip
    mem.seed_agent_message("ten_default", s["case_id"], "You're approved!", "approve.t1")
    mem.seed_payment("ten_default", s["case_id"], "ORDER1")
    resp = await client.get(f"/v1/cases/{s['case_id']}", headers=bearer(s["session_token"]))
    assert resp.status_code == 200
    view = resp.json()
    assert view["status"] == "awaiting_payment"
    assert "risk_score" not in view["profile"]
    assert view["checks"] == [
        {"check": "sanctions", "status": "pass", "action_url": None,
         "completed_at": view["checks"][0]["completed_at"]},
    ]  # fmt: skip
    assert view["decision"]["message"] == "You're approved!"
    assert view["decision"]["monthly_limit"] == {"amount_minor": 200000, "currency": "USD"}
    assert set(view["decision"]) == {
        "tier", "template_id", "message", "monthly_limit", "conditions", "decided_at",
        "bundle_version",
    }  # fmt: skip
    assert "score" not in view["integration"]["primary"]
    assert view["payment"]["approve_url"] == "https://pay.example/approve"
    assert view["last_event_cursor"] == "1"
    assert resp.headers["cache-control"] == "no-store"


async def test_workflow_unavailable_returns_503_then_replay_heals(
    client: httpx.AsyncClient, deps: Deps
) -> None:
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    workflows.fail = True
    key = idem()
    first = await client.post("/v1/sessions", headers=key)
    assert first.status_code == 503
    assert first.headers["retry-after"] == "2"
    workflows.fail = False
    retry = await client.post("/v1/sessions", headers=key)
    assert retry.status_code == 201
    assert retry.headers["idempotent-replayed"] == "true"
    # The first attempt released no token, so the healing retry gets one, exactly once.
    assert retry.json()["session_token"]
    assert workflows.started == [(retry.json()["case_id"], "ten_default")]
    again = await client.post("/v1/sessions", headers=key)
    assert (again.status_code, again.json()["code"]) == (409, "session_already_issued")
