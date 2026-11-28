"""Middesk US KYB adapter (https://docs.middesk.com/reference).

Not on the J1 path (tax_id runs in the Persona inquiry); available for `kyb_provider: middesk`
country blocks. Middesk is asynchronous: `verify` creates the business, `get_result` reads the
review outcome (or raises `NotFinalError`).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from onboardkit_policy import CheckResult
from onboardkit_policy.models import CheckStatus
from onboardkit_providers.errors import NotFinalError, VendorResponseInvalidError
from onboardkit_providers.http import VendorHttpClient, json_object
from onboardkit_providers.ids import idempotency_key
from onboardkit_providers.models import KybRef, KybSubject
from onboardkit_providers.results import check_result

_STATUS: dict[str, CheckStatus] = {
    "approved": "pass",
    "rejected": "fail",
    "in_review": "review",
    "in_audit": "review",
}


def build_business(subject: KybSubject) -> dict[str, Any]:
    body: dict[str, Any] = {"name": subject.legal_name, "external_id": subject.external_id}
    if subject.tin:
        body["tin"] = {"tin": subject.tin}
    if subject.address_line1 and subject.city and subject.state and subject.postal_code:
        body["addresses"] = [
            {
                "address_line1": subject.address_line1,
                "city": subject.city,
                "state": subject.state,
                "postal_code": subject.postal_code,
            }
        ]
    return body


class MiddeskKyb:
    name = "middesk"

    def __init__(self, client: VendorHttpClient) -> None:
        self._http = client

    async def verify(self, subject: KybSubject) -> KybRef:
        resp = await self._http.request(
            "create_business",
            "POST",
            "/v1/businesses",
            json=build_business(subject),
            idempotency_key=idempotency_key("middesk.create_business", subject.external_id),
        )
        body = json_object(resp, self.name, "create_business")
        if not isinstance(body.get("id"), str):
            raise VendorResponseInvalidError(self.name, "create_business", "missing id")
        return KybRef(id=body["id"], status=str(body.get("status", "open")))

    async def get_result(self, business_id: str) -> CheckResult:
        resp = await self._http.request(
            "get_business", "GET", f"/v1/businesses/{quote(business_id, safe='')}"
        )
        status = json_object(resp, self.name, "get_business").get("status")
        if not isinstance(status, str):
            raise VendorResponseInvalidError(self.name, "get_business", "missing status")
        mapped = _STATUS.get(status)
        if mapped is None:
            raise NotFinalError(self.name, "get_business", status)
        return check_result("business_registration", mapped, provider=self.name)
