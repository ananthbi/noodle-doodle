"""Run a mutating command under an Idempotency-Key in one tenant transaction.

Stored response bodies may carry private keys prefixed with `_` (e.g. the ids a post-commit signal
needs). They are persisted for replay and stripped from the HTTP response.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request

from onboardkit_api import idempotency as idem
from onboardkit_api.deps import Deps
from onboardkit_api.store import IdemScope, TenantUow
from onboardkit_core.case_events import CaseEventRecord


@dataclass
class CommandResult:
    status: int
    body: dict[str, Any]
    #: Events appended by this command (published after commit; not stored).
    events: Sequence[CaseEventRecord] = field(default_factory=tuple)
    replayed: bool = False
    #: The idempotency scope the command ran under (set by `run_command`).
    scope: IdemScope | None = None


def public_body(body: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if not k.startswith("_")}


async def run_command(
    deps: Deps,
    request: Request,
    *,
    tenant_id: str,
    principal_key: str,
    raw_body: bytes,
    work: Callable[[TenantUow], Awaitable[CommandResult]],
) -> CommandResult:
    key = idem.parse_idempotency_key(request.headers.get("idempotency-key"))
    server_secret = deps.settings.secret("session_jwt_secret")
    scope = IdemScope(
        tenant_id,
        principal_key,
        request.method,
        request.url.path,
        idem.stored_key(key, server_secret),
    )
    fingerprint = idem.request_fingerprint(raw_body, idem.fingerprint_key(server_secret))
    async with deps.store.tenant(tenant_id) as uow:
        outcome = await idem.begin(uow, scope, fingerprint)
        if isinstance(outcome, idem.Replay):
            return CommandResult(outcome.status, dict(outcome.body), replayed=True, scope=scope)
        result = await work(uow)
        await idem.complete(uow, scope, result.status, result.body)
    result.scope = scope
    return result


async def publish_events(deps: Deps, events: Sequence[CaseEventRecord]) -> None:
    """Best effort: SSE readers recover from the table if a notification is lost."""
    for record in events:
        try:
            await deps.bus.publish(record)
        except Exception:  # noqa: S112 - notification loss is tolerated by design
            continue


def replay_headers(result: CommandResult) -> dict[str, str]:
    return {idem.REPLAY_HEADER: "true"} if result.replayed else {}
