"""HTTP clients for the internal ``fetcher`` and ``vault`` services.

Each request carries ``Authorization: Bearer <internal token>``: a 60 s HS256 JWT minted by
``onboardkit_core.auth.mint_internal_token`` with ``sub=worker`` and ``aud=<target>`` (brief:
internal calls). Request and response bodies are never logged (page text, tokens and vendor
responses stay out of logs).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from onboardkit_core.auth import ServiceName, mint_internal_token
from onboardkit_worker.ports import FetchResult

DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=2.0)


def with_scheme(url: str) -> str:
    """Merchants type bare handles (`instagram.com/mayaslowburn`); the fetcher only accepts
    absolute http(s) URLs (`blocked_reason: scheme_not_allowed` otherwise), so default to https."""
    stripped = url.strip()
    if "://" in stripped:
        return stripped
    return "https://" + stripped.removeprefix("//")


class _InternalClient:
    def __init__(
        self,
        base_url: str,
        secret: str,
        audience: ServiceName,
        *,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._secret = secret
        self._audience: ServiceName = audience
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )

    def _headers(self) -> dict[str, str]:
        token = mint_internal_token(self._secret, caller="worker", audience=self._audience)
        return {"Authorization": f"Bearer {token}"}

    async def _post(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        resp = await self._http.post(path, json=dict(body), headers=self._headers())
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("unexpected response shape")
        return data

    async def aclose(self) -> None:
        await self._http.aclose()


class FetcherClient(_InternalClient):
    def __init__(self, base_url: str, secret: str, **kw: Any) -> None:
        super().__init__(base_url, secret, "fetcher", **kw)

    async def fetch(self, url: str) -> FetchResult:
        d = await self._post("/internal/v1/fetch", {"url": with_scheme(url)})
        return FetchResult(
            requested_url=str(d.get("requested_url", url)),
            final_url=d.get("final_url"),
            status=d.get("status"),
            text=str(d.get("text") or ""),
            content_sha256=d.get("content_sha256"),
            truncated=bool(d.get("truncated", False)),
            blocked_reason=d.get("blocked_reason"),
        )


class VaultClient(_InternalClient):
    def __init__(self, base_url: str, secret: str, **kw: Any) -> None:
        super().__init__(base_url, secret, "vault", **kw)

    async def tokenize(self, tenant_id: str, subject_id: str, field_name: str, value: str) -> str:
        d = await self._post(
            "/internal/v1/tokens",
            {"tenant_id": tenant_id, "subject_id": subject_id, "field": field_name, "value": value},
        )
        token = d.get("token")
        if not isinstance(token, str):
            raise ValueError("vault returned no token")
        return token

    async def forward(
        self,
        tenant_id: str,
        vendor: str,
        operation: str,
        tokens: Mapping[str, str],
        params: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        d = await self._post(
            "/internal/v1/forward",
            {
                "tenant_id": tenant_id,
                "vendor": vendor,
                "operation": operation,
                "tokens": dict(tokens),
                "params": dict(params),
            },
        )
        resp = d.get("vendor_response")
        if not isinstance(resp, dict):
            raise ValueError("vault forward returned no vendor_response")
        return resp
