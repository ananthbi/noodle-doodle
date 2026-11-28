"""Client for the internal vault service (`POST /internal/v1/tokens`).

PII goes in, a `tok_` token comes out. Request and response bodies are never logged.
"""

from __future__ import annotations

from typing import Protocol

import httpx
from opentelemetry import trace

from onboardkit_core.auth import mint_internal_token
from onboardkit_core.ids import is_valid_id

_tracer = trace.get_tracer("onboardkit_api.vault")


class VaultUnavailableError(Exception):
    pass


class VaultClient(Protocol):
    async def tokenize(self, tenant_id: str, subject_id: str, field: str, value: str) -> str: ...


class HttpVaultClient:
    def __init__(self, base_url: str, internal_secret: str, timeout_s: float = 2.0) -> None:
        self._base = base_url.rstrip("/")
        self._secret = internal_secret
        self._client = httpx.AsyncClient(timeout=timeout_s)

    async def tokenize(self, tenant_id: str, subject_id: str, field: str, value: str) -> str:
        token = mint_internal_token(self._secret, caller="api", audience="vault")
        with _tracer.start_as_current_span("vault.tokenize", attributes={"vault.field": field}):
            try:
                resp = await self._client.post(
                    f"{self._base}/internal/v1/tokens",
                    json={
                        "tenant_id": tenant_id,
                        "subject_id": subject_id,
                        "field": field,
                        "value": value,
                    },
                    headers={"Authorization": f"Bearer {token}"},
                )
                resp.raise_for_status()
                result = resp.json().get("token")
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                raise VaultUnavailableError from exc
        if not isinstance(result, str) or not is_valid_id("tok", result):
            raise VaultUnavailableError
        return result

    async def aclose(self) -> None:
        await self._client.aclose()
