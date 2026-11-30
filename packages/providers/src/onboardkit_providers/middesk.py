"""Middesk US KYB adapter (https://docs.middesk.com/reference).

Not on the J1 path (tax_id runs in the Persona inquiry); available for `kyb_provider: middesk`
country blocks. Middesk is asynchronous: `verify` creates the business, `get_result` reads the
review outcome (or raises `NotFinalError`).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from onboardkit_policy import CheckResult, IndustryCode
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


_NAICS = re.compile(r"^[0-9]{2,6}$")


def naics_code(business: dict[str, Any]) -> IndustryCode | None:
    """The business's NAICS code from Middesk's industry classification, normalized.

    VERIFY IN SANDBOX: the shape assumed here (``industry_classification.categories[]`` with a
    ``classification_system`` of ``NAICS`` and the code in ``code`` / ``naics_code`` /
    ``category``) follows Middesk's docs and has not been checked against a recorded sandbox
    response yet. Anything else yields None, so corroboration simply does not happen (the case
    falls back to merchant choice or review); it can never approve on its own.
    """
    classification = business.get("industry_classification")
    categories = classification.get("categories") if isinstance(classification, dict) else None
    for cat in categories if isinstance(categories, list) else []:
        if not isinstance(cat, dict):
            continue
        system = str(cat.get("classification_system", "NAICS")).upper()
        if system != "NAICS":
            continue
        for key in ("code", "naics_code", "category"):
            value = cat.get(key)
            if isinstance(value, str | int) and _NAICS.fullmatch(str(value)):
                return IndustryCode(scheme="naics", code=str(value))
    return None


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
        body = json_object(resp, self.name, "get_business")
        status = body.get("status")
        if not isinstance(status, str):
            raise VendorResponseInvalidError(self.name, "get_business", "missing status")
        mapped = _STATUS.get(status)
        if mapped is None:
            raise NotFinalError(self.name, "get_business", status)
        return check_result(
            "business_registration", mapped, provider=self.name, industry_code=naics_code(body)
        )
