"""Idempotency-Key semantics (draft-ietf-httpapi-idempotency-key-header + data-model.md)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from onboardkit_api import idempotency as idem_mod
from onboardkit_api.deps import Deps
from onboardkit_api.problems import ProblemError
from onboardkit_api.store import IdemRecord, IdemScope
from onboardkit_api.testing import FakeWorkflows, MemoryStore, MemoryTenantUow, bearer

NewSession = Callable[[], Awaitable[dict[str, Any]]]
KEY = "0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (KEY, KEY),
        (f'"{KEY}"', KEY),
        (" " + KEY + " ", KEY),
        ("abcdefghijklmnop", "abcdefghijklmnop"),
    ],
)
def test_parse_key_accepts_bare_and_sf_string(raw: str, expected: str) -> None:
    assert idem_mod.parse_idempotency_key(raw) == expected


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (None, "idempotency_key_missing"),
        ("", "idempotency_key_missing"),
        ("short", "malformed_request"),
        (f'"{KEY}', "malformed_request"),
        ("has spaces in the middle!!", "malformed_request"),
    ],
)
def test_parse_key_rejects(raw: str | None, code: str) -> None:
    with pytest.raises(ProblemError) as err:
        idem_mod.parse_idempotency_key(raw)
    assert err.value.code == code


def test_fingerprint_is_canonical_and_keyed() -> None:
    key = idem_mod.fingerprint_key("server-secret")
    a = idem_mod.request_fingerprint(b'{"a": 1, "b": [1, 2]}', key)
    b = idem_mod.request_fingerprint(b'{"b":[1,2],"a":1}', key)
    assert a == b
    assert a != idem_mod.request_fingerprint(b'{"a": 2, "b": [1, 2]}', key)
    assert a != idem_mod.request_fingerprint(
        b'{"a": 1, "b": [1, 2]}', idem_mod.fingerprint_key("x")
    )
    assert idem_mod.request_fingerprint(b"", key) == idem_mod.request_fingerprint(b"  ", key)
    assert len(idem_mod.request_fingerprint(b"not json", key)) == 64


async def test_begin_outcomes() -> None:
    store = MemoryStore()
    scope = IdemScope("ten_default", "p", "POST", "/v1/x", KEY)
    async with store.tenant("ten_default") as uow:
        assert isinstance(await idem_mod.begin(uow, scope, "h1"), idem_mod.Fresh)
        with pytest.raises(ProblemError) as in_progress:
            await idem_mod.begin(uow, scope, "h1")
        assert in_progress.value.code == "idempotency_request_in_progress"
        with pytest.raises(ProblemError) as reused:
            await idem_mod.begin(uow, scope, "h2")
        assert reused.value.code == "idempotency_key_reused"
        await idem_mod.complete(uow, scope, 202, {"ok": True})
        replay = await idem_mod.begin(uow, scope, "h1")
        assert replay == idem_mod.Replay(202, {}, {"ok": True})


async def test_expired_key_can_be_reused() -> None:
    store = MemoryStore()
    scope = IdemScope("ten_default", "p", "POST", "/v1/x", KEY)
    store.state.idem[scope] = IdemRecord(
        "old", "completed", 201, {}, {"x": 1}, datetime.now(UTC) - timedelta(seconds=1)
    )
    async with store.tenant("ten_default") as uow:
        assert isinstance(uow, MemoryTenantUow)
        assert isinstance(await idem_mod.begin(uow, scope, "new"), idem_mod.Fresh)


async def test_missing_key_is_400(client: httpx.AsyncClient) -> None:
    resp = await client.post("/v1/sessions")
    assert resp.status_code == 400
    assert resp.json()["code"] == "idempotency_key_missing"


async def test_replay_same_body_returns_stored_response(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    headers = {**bearer(s["session_token"]), "Idempotency-Key": str(uuid.uuid4())}
    url = f"/v1/cases/{s['case_id']}/messages"
    first = await client.post(url, headers=headers, json={"text": "hello"})
    second = await client.post(
        url,
        headers={**headers, "Content-Type": "application/json"},
        content=b'{ "text" : "hello" }',
    )
    assert first.status_code == second.status_code == 202
    assert second.json() == first.json()
    assert second.headers["idempotent-replayed"] == "true"
    assert "idempotent-replayed" not in first.headers
    store = deps.store
    assert isinstance(store, MemoryStore)
    merchant_msgs = [m for m in store.state.messages.values() if m[2].role == "merchant"]
    assert len(merchant_msgs) == 1  # the command ran once
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    # The signal is re-sent on replay with the same DBOS idempotency key (heals a failed send).
    assert [w[3] for w in workflows.sent] == [workflows.sent[0][3]] * 2


async def test_same_key_different_body_is_422(
    client: httpx.AsyncClient, new_session: NewSession
) -> None:
    s = await new_session()
    headers = {**bearer(s["session_token"]), "Idempotency-Key": str(uuid.uuid4())}
    url = f"/v1/cases/{s['case_id']}/messages"
    assert (await client.post(url, headers=headers, json={"text": "a"})).status_code == 202
    resp = await client.post(url, headers=headers, json={"text": "b"})
    assert resp.status_code == 422
    assert resp.json()["code"] == "idempotency_key_reused"


async def test_failed_command_does_not_store_key(
    client: httpx.AsyncClient, deps: Deps, new_session: NewSession
) -> None:
    s = await new_session()
    store = deps.store
    assert isinstance(store, MemoryStore)
    store.set_case(s["case_id"], status="live")
    headers = {**bearer(s["session_token"]), "Idempotency-Key": str(uuid.uuid4())}
    url = f"/v1/cases/{s['case_id']}/messages"
    assert (await client.post(url, headers=headers, json={"text": "a"})).status_code == 409
    store.set_case(s["case_id"], status="intake")
    assert (await client.post(url, headers=headers, json={"text": "a"})).status_code == 202


async def test_keys_are_scoped_per_principal(
    client: httpx.AsyncClient, new_session: NewSession
) -> None:
    a, b = await new_session(), await new_session()
    key = str(uuid.uuid4())
    for s in (a, b):
        resp = await client.post(
            f"/v1/cases/{s['case_id']}/messages",
            headers={**bearer(s["session_token"]), "Idempotency-Key": key},
            json={"text": "same key, different principal"},
        )
        assert resp.status_code == 202
        assert "idempotent-replayed" not in resp.headers


async def test_session_replay_never_reissues_a_token(client: httpx.AsyncClient, deps: Deps) -> None:
    """Someone else who learns the Idempotency-Key (logs, proxy, APM) and replays it within 24 h
    must not get a bearer token for the victim's case."""
    raw_key = str(uuid.uuid4())
    headers = {"Idempotency-Key": raw_key}
    first_resp = await client.post("/v1/sessions", headers=headers)
    assert first_resp.status_code == 201
    first = first_resp.json()
    assert first["session_token"]
    for _ in range(2):
        attacker = await client.post("/v1/sessions", headers=headers)
        assert attacker.status_code == 409
        assert attacker.json()["code"] == "session_already_issued"
        assert "session_token" not in attacker.text
        assert first["case_id"] not in attacker.text
        assert attacker.headers["cache-control"] == "no-store"
    store = deps.store
    assert isinstance(store, MemoryStore)
    stored = [r.response_body for r in store.state.idem.values()]
    assert all("session_token" not in (b or {}) for b in stored)
    # The raw key is never persisted (only a keyed HMAC of it).
    assert all(raw_key not in scope.key for scope in store.state.idem)
    # A fresh key still works.
    fresh = await client.post("/v1/sessions", headers={"Idempotency-Key": str(uuid.uuid4())})
    assert fresh.status_code == 201


async def test_stored_key_is_keyed_hmac() -> None:
    a = idem_mod.stored_key(KEY, "secret-a")
    assert a == idem_mod.stored_key(KEY, "secret-a")
    assert a != idem_mod.stored_key(KEY, "secret-b")
    assert KEY not in a
    assert len(a) == 64


async def test_claim_once_is_single_use() -> None:
    store = MemoryStore()
    scope = IdemScope("ten_default", "p", "POST", "/v1/x", KEY)
    async with store.tenant("ten_default") as uow:
        assert not await uow.idem_claim_once(scope, "_m")  # no row
        await idem_mod.begin(uow, scope, "h1")
        assert not await uow.idem_claim_once(scope, "_m")  # still in progress
        await idem_mod.complete(uow, scope, 201, {"ok": True})
        assert await uow.idem_claim_once(scope, "_m")
        assert not await uow.idem_claim_once(scope, "_m")
    async with store.tenant("ten_other") as other:
        assert not await other.idem_claim_once(scope, "_n")
