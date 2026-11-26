"""Payment providers. The integrate agent creates the merchant's first payment artifact here."""
from __future__ import annotations

import base64
import json
import os
import urllib.request
import uuid
from typing import Protocol


class PaymentsProvider(Protocol):
    name: str

    def create_payment_link(self, case_id: str, amount: float, currency: str, description: str) -> dict: ...
    def simulate_payment(self, link_id: str) -> dict: ...


class MockPayments:
    name = "mock"

    def __init__(self):
        self.links: dict[str, dict] = {}

    def create_payment_link(self, case_id: str, amount: float, currency: str, description: str) -> dict:
        link_id = "pl_" + uuid.uuid4().hex[:10]
        link = {"id": link_id, "url": f"https://sandbox.onboardkit.dev/pay/{link_id}", "amount": amount,
                "currency": currency, "description": description, "case_id": case_id, "status": "open"}
        self.links[link_id] = link
        return link

    def simulate_payment(self, link_id: str) -> dict:
        link = self.links.get(link_id)
        if not link:
            raise KeyError(link_id)
        link["status"] = "paid"
        return {"event": "payment.completed", "link_id": link_id, "amount": link["amount"],
                "currency": link["currency"]}


class PayPalSandboxPayments:
    """Creates a real order in the PayPal *sandbox* (Orders v2) and returns its buyer-approval link.

    Needs PAYPAL_CLIENT_ID / PAYPAL_CLIENT_SECRET for a sandbox app and outbound network access.
    Not exercised in this repo's tests (the build environment is offline). Payment completion
    arrives via webhook when a sandbox buyer approves, so simulate_payment is not supported.
    """

    name = "paypal-sandbox"
    BASE = "https://api-m.sandbox.paypal.com"

    def __init__(self):
        self.client_id = os.environ["PAYPAL_CLIENT_ID"]
        self.secret = os.environ["PAYPAL_CLIENT_SECRET"]

    def _token(self) -> str:
        auth = base64.b64encode(f"{self.client_id}:{self.secret}".encode()).decode()
        req = urllib.request.Request(f"{self.BASE}/v1/oauth2/token", data=b"grant_type=client_credentials",
                                     headers={"Authorization": f"Basic {auth}"}, method="POST")
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())["access_token"]

    def create_payment_link(self, case_id: str, amount: float, currency: str, description: str) -> dict:
        body = {"intent": "CAPTURE", "purchase_units": [{
            "reference_id": case_id, "description": description[:127],
            "amount": {"currency_code": currency, "value": f"{amount:.2f}"}}]}
        req = urllib.request.Request(
            f"{self.BASE}/v2/checkout/orders", data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json",
                     "PayPal-Request-Id": f"{case_id}-first-link"})  # idempotency key
        with urllib.request.urlopen(req, timeout=20) as r:
            order = json.loads(r.read())
        approve = next(l["href"] for l in order["links"] if l["rel"] in ("approve", "payer-action"))
        return {"id": order["id"], "url": approve, "amount": amount, "currency": currency,
                "description": description, "case_id": case_id, "status": "open"}

    def simulate_payment(self, link_id: str) -> dict:
        raise NotImplementedError("Approve the order as a sandbox buyer; completion arrives by webhook.")


def default_payments() -> PaymentsProvider:
    if os.environ.get("PAYPAL_CLIENT_ID") and os.environ.get("PAYPAL_CLIENT_SECRET"):
        return PayPalSandboxPayments()
    return MockPayments()
