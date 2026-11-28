"""Enqueue and signal case workflows through the DBOS client (ADR-0005).

Names come from `onboardkit_core.constants` so the worker registers the same ones. Payloads carry
ids,
codes and numbers only. Both operations are idempotent: enqueue uses the deterministic workflow id
(`workflow_id_for_case`), and send carries an idempotency key.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Protocol

from opentelemetry import trace

from onboardkit_core.constants import (
    DBOS_APP_NAME,
    ONBOARDING_QUEUE,
    ONBOARDING_WORKFLOW,
    workflow_id_for_case,
)

_tracer = trace.get_tracer("onboardkit_api.workflows")


class WorkflowUnavailableError(Exception):
    """DBOS (its system database) could not be reached; the caller returns 503."""


class WorkflowGateway(Protocol):
    async def start_onboarding(self, case_id: str, tenant_id: str) -> None: ...
    async def send(
        self, case_id: str, topic: str, payload: Mapping[str, Any], idempotency_key: str
    ) -> None: ...


def _sync_url(url: str) -> str:
    """DBOS uses a sync driver for its system database; strip the asyncpg dialect."""
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


class DbosWorkflowGateway:
    """Talks to DBOS system tables directly (no worker round trip), so it works while the worker
    is scaled to zero; the worker picks the work up on start."""

    def __init__(self, system_database_url: str, timeout_s: float = 2.0) -> None:
        self._url = _sync_url(system_database_url)
        self._timeout_s = timeout_s
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            from dbos import DBOSClient

            self._client = DBOSClient(system_database_url=self._url, application_name=DBOS_APP_NAME)
        return self._client

    async def start_onboarding(self, case_id: str, tenant_id: str) -> None:
        from dbos import EnqueueOptions

        options: EnqueueOptions = {
            "workflow_name": ONBOARDING_WORKFLOW,
            "queue_name": ONBOARDING_QUEUE,
            "workflow_id": workflow_id_for_case(case_id),
            "workflow_id_reuse_policy": "return-existing",
        }
        with _tracer.start_as_current_span("dbos.enqueue", attributes={"case_id": case_id}):
            try:
                await asyncio.wait_for(
                    self._get_client().enqueue_async(options, case_id, tenant_id),
                    timeout=self._timeout_s,
                )
            except Exception as exc:
                raise WorkflowUnavailableError from exc

    async def send(
        self, case_id: str, topic: str, payload: Mapping[str, Any], idempotency_key: str
    ) -> None:
        with _tracer.start_as_current_span(
            "dbos.send", attributes={"case_id": case_id, "dbos.topic": topic}
        ):
            try:
                await asyncio.wait_for(
                    self._get_client().send_async(
                        workflow_id_for_case(case_id),
                        dict(payload),
                        topic,
                        idempotency_key,
                    ),
                    timeout=self._timeout_s,
                )
            except Exception as exc:
                raise WorkflowUnavailableError from exc
