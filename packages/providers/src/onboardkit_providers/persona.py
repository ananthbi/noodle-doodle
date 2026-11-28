"""Persona hosted-inquiry KYC adapter (https://docs.withpersona.com/reference).

The merchant completes ID + selfie (and TIN, if the template collects it) on Persona's hosted flow,
so raw identity data never touches our systems (ADR-0008). We keep only the inquiry id and status.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from onboardkit_policy import CheckResult
from onboardkit_policy.models import CheckStatus
from onboardkit_providers.errors import NotFinalError, VendorResponseInvalidError
from onboardkit_providers.http import VendorHttpClient, json_object
from onboardkit_providers.ids import idempotency_key
from onboardkit_providers.models import InquiryRef, KycWebhookEvent
from onboardkit_providers.results import check_result
from onboardkit_providers.signing import persona_verify
from onboardkit_providers.telemetry import webhook_verifications

PERSONA_API_VERSION = "2023-01-05"

# Inquiry status -> terminal identity status. created/pending are in flight (NotFinalError).
_INQUIRY_STATUS: dict[str, CheckStatus] = {
    "approved": "pass",
    "completed": "pass",
    "needs_review": "review",
    "declined": "fail",
    "failed": "fail",
    "expired": "error",
}
_VERIFICATION_STATUS: dict[str, CheckStatus] = {
    "passed": "pass",
    "failed": "fail",
    "requires_retry": "review",
}


class PersonaKyc:
    name = "persona"

    def __init__(
        self,
        client: VendorHttpClient,
        *,
        template_id: str,
        hosted_base_url: str,
        webhook_secret: str,
    ) -> None:
        self._http = client
        self._template_id = template_id
        self._hosted_base = hosted_base_url.rstrip("/")
        self._webhook_secret = webhook_secret

    async def create_inquiry(self, case_id: str, tenant_id: str) -> InquiryRef:
        resp = await self._http.request(
            "create_inquiry",
            "POST",
            "/api/v1/inquiries",
            json={
                "data": {
                    "attributes": {
                        "inquiry-template-id": self._template_id,
                        "reference-id": case_id,
                    }
                }
            },
            idempotency_key=idempotency_key("persona.create_inquiry", tenant_id, case_id),
        )
        data = json_object(resp, self.name, "create_inquiry").get("data")
        if not isinstance(data, dict) or not isinstance(data.get("id"), str):
            raise VendorResponseInvalidError(self.name, "create_inquiry", "missing data.id")
        inquiry_id: str = data["id"]
        return InquiryRef(
            id=inquiry_id,
            hosted_url=f"{self._hosted_base}/verify?inquiry-id={quote(inquiry_id)}",
        )

    async def _fetch(self, inquiry_id: str) -> dict[str, Any]:
        resp = await self._http.request(
            "get_inquiry",
            "GET",
            f"/api/v1/inquiries/{quote(inquiry_id, safe='')}",
            params={"include": "verifications"},
        )
        return json_object(resp, self.name, "get_inquiry")

    def _identity(self, body: dict[str, Any]) -> CheckResult:
        data = body.get("data")
        attrs = data.get("attributes") if isinstance(data, dict) else None
        status = attrs.get("status") if isinstance(attrs, dict) else None
        if not isinstance(status, str):
            raise VendorResponseInvalidError(self.name, "get_inquiry", "missing status")
        mapped = _INQUIRY_STATUS.get(status)
        if mapped is None:
            raise NotFinalError(self.name, "get_inquiry", status)
        return check_result(
            "identity",
            mapped,
            provider=self.name,
            error_code="inquiry_expired" if status == "expired" else None,
        )

    async def get_inquiry(self, inquiry_id: str) -> CheckResult:
        return self._identity(await self._fetch(inquiry_id))

    async def get_inquiry_checks(self, inquiry_id: str) -> list[CheckResult]:
        body = await self._fetch(inquiry_id)
        results = [self._identity(body)]
        included = body.get("included")
        for item in included if isinstance(included, list) else []:
            if not isinstance(item, dict):
                continue
            vtype = str(item.get("type", ""))
            attrs = item.get("attributes")
            vstatus = attrs.get("status") if isinstance(attrs, dict) else None
            if ("tin" in vtype or "database" in vtype) and vstatus in _VERIFICATION_STATUS:
                results.append(
                    check_result(
                        "tax_id",
                        _VERIFICATION_STATUS[str(vstatus)],
                        provider=self.name,
                    )
                )
                break
        return results

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        ok = persona_verify(self._webhook_secret, headers, body)
        webhook_verifications.add(1, {"vendor": self.name, "valid": ok})
        return ok

    def parse_webhook(self, body: bytes) -> KycWebhookEvent:
        return parse_persona_webhook(body)


def parse_persona_webhook(body: bytes) -> KycWebhookEvent:
    """Extract ids/status from a verified Persona event; other inquiry fields are ignored."""
    try:
        event = json.loads(body)
        data = event["data"]
        attrs = data["attributes"]
        inquiry = attrs["payload"]["data"]
        status = inquiry.get("attributes", {}).get("status")
        return KycWebhookEvent(
            vendor_event_id=str(data["id"]),
            event_name=str(attrs["name"]),
            inquiry_id=str(inquiry["id"]),
            status=str(status) if status is not None else None,
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise VendorResponseInvalidError("persona", "parse_webhook", "unexpected shape") from exc


def persona_headers() -> dict[str, str]:
    return {"Persona-Version": PERSONA_API_VERSION, "Accept": "application/json"}
