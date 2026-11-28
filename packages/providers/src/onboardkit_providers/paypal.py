"""PayPal Orders v2 sandbox adapter + webhook verification.

* Orders: https://developer.paypal.com/docs/api/orders/v2/ (`PayPal-Request-Id` = idempotency key).
* Webhooks: https://developer.paypal.com/api/rest/webhooks/rest/ (postback to
  `/v1/notifications/verify-webhook-signature`). In mock mode the mock server signs PayPal-shaped
  events with Standard Webhooks instead (it cannot hold PayPal's signing certificate).
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from onboardkit_providers.errors import ProviderError, VendorResponseInvalidError
from onboardkit_providers.http import VendorHttpClient, json_object
from onboardkit_providers.ids import idempotency_key
from onboardkit_providers.models import PaymentArtifact, PaymentWebhookEvent
from onboardkit_providers.signing import REPLAY_WINDOW_S, standard_webhooks_verify
from onboardkit_providers.telemetry import webhook_verifications

ZERO_DECIMAL = frozenset({"JPY", "KRW", "HUF", "TWD"})
COMPLETED_EVENTS = frozenset({"PAYMENT.CAPTURE.COMPLETED", "CHECKOUT.ORDER.COMPLETED"})
WebhookScheme = Literal["paypal", "standard"]


def minor_to_decimal(amount_minor: int, currency: str) -> str:
    if currency in ZERO_DECIMAL:
        return str(amount_minor)
    return f"{amount_minor // 100}.{amount_minor % 100:02d}"


def decimal_to_minor(value: str, currency: str) -> int:
    exponent = 0 if currency in ZERO_DECIMAL else 2
    return int((Decimal(value) * (10**exponent)).to_integral_value())


class PayPalPayments:
    name = "paypal"

    def __init__(
        self,
        client: VendorHttpClient,
        *,
        client_id: str,
        client_secret: str,
        webhook_scheme: WebhookScheme,
        webhook_id: str = "",
        webhook_secret: str = "",
    ) -> None:
        self._http = client
        self._basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._scheme = webhook_scheme
        self._webhook_id = webhook_id
        self._webhook_secret = webhook_secret
        self._token: str | None = None
        self._token_expires = 0.0
        self._lock = asyncio.Lock()

    async def auth_headers(self) -> dict[str, str]:
        async with self._lock:
            if self._token is None or time.monotonic() >= self._token_expires:
                resp = await self._http.request(
                    "oauth_token",
                    "POST",
                    "/v1/oauth2/token",
                    data={"grant_type": "client_credentials"},
                    headers={"Authorization": f"Basic {self._basic}"},
                    use_auth=False,
                )
                body = json_object(resp, self.name, "oauth_token")
                token = body.get("access_token")
                if not isinstance(token, str):
                    raise VendorResponseInvalidError(
                        self.name, "oauth_token", "missing access_token"
                    )
                ttl = int(body.get("expires_in", 300))
                self._token = token
                self._token_expires = time.monotonic() + max(ttl - 60, 30)
            return {"Authorization": f"Bearer {self._token}"}

    async def create_test_order(
        self, case_id: str, amount_minor: int, currency: str
    ) -> PaymentArtifact:
        body = {
            "intent": "CAPTURE",
            "purchase_units": [
                {
                    "reference_id": case_id,
                    "custom_id": case_id,
                    "description": "OnboardKit sandbox test payment",
                    "amount": {
                        "currency_code": currency,
                        "value": minor_to_decimal(amount_minor, currency),
                    },
                }
            ],
        }
        resp = await self._http.request(
            "create_order",
            "POST",
            "/v2/checkout/orders",
            json=body,
            headers={"Prefer": "return=minimal"},
            idempotency_key=idempotency_key("paypal.create_order", case_id),
            idempotency_header="PayPal-Request-Id",
        )
        order = json_object(resp, self.name, "create_order")
        links = order.get("links")
        approve = next(
            (
                link.get("href")
                for link in (links if isinstance(links, list) else [])
                if isinstance(link, dict) and link.get("rel") in ("approve", "payer-action")
            ),
            None,
        )
        if not isinstance(order.get("id"), str) or not isinstance(approve, str):
            raise VendorResponseInvalidError(
                self.name, "create_order", "missing id or approve link"
            )
        return PaymentArtifact(
            order_id=order["id"], approve_url=approve, amount_minor=amount_minor, currency=currency
        )

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        if self._scheme == "standard":
            ok = standard_webhooks_verify(self._webhook_secret, headers, body)
        else:
            ok = await self._verify_paypal(headers, body)
        webhook_verifications.add(1, {"vendor": self.name, "valid": ok})
        return ok

    async def _verify_paypal(self, headers: Mapping[str, str], body: bytes) -> bool:
        h = {k.lower(): v for k, v in headers.items()}
        required = (
            "paypal-auth-algo",
            "paypal-cert-url",
            "paypal-transmission-id",
            "paypal-transmission-sig",
            "paypal-transmission-time",
        )
        if not self._webhook_id or any(not h.get(k) for k in required):
            return False
        try:
            sent = datetime.fromisoformat(h["paypal-transmission-time"].replace("Z", "+00:00"))
            event = json.loads(body)
        except ValueError:
            return False
        if sent.tzinfo is None or abs((datetime.now(UTC) - sent).total_seconds()) > REPLAY_WINDOW_S:
            return False
        try:
            resp = await self._http.request(
                "verify_webhook",
                "POST",
                "/v1/notifications/verify-webhook-signature",
                json={
                    "auth_algo": h["paypal-auth-algo"],
                    "cert_url": h["paypal-cert-url"],
                    "transmission_id": h["paypal-transmission-id"],
                    "transmission_sig": h["paypal-transmission-sig"],
                    "transmission_time": h["paypal-transmission-time"],
                    "webhook_id": self._webhook_id,
                    "webhook_event": event,
                },
            )
        except ProviderError:
            return False  # fail closed; PayPal retries delivery
        return (
            json_object(resp, self.name, "verify_webhook").get("verification_status") == "SUCCESS"
        )

    def parse_webhook(self, body: bytes) -> PaymentWebhookEvent:
        return parse_paypal_webhook(body)


def parse_paypal_webhook(body: bytes) -> PaymentWebhookEvent:
    """Extract ids/amount from a (verified) PayPal event. Payer details are never read."""
    try:
        event: dict[str, Any] = json.loads(body)
        event_type = str(event["event_type"])
        resource = event["resource"]
        if event_type.startswith("PAYMENT.CAPTURE."):
            order_id = resource["supplementary_data"]["related_ids"]["order_id"]
            amount = resource.get("amount")
        else:
            order_id = resource["id"]
            units = resource.get("purchase_units") or [{}]
            amount = units[0].get("amount")
        minor = currency = None
        if isinstance(amount, dict):
            currency = str(amount["currency_code"])
            minor = decimal_to_minor(str(amount["value"]), currency)
        return PaymentWebhookEvent(
            vendor_event_id=str(event["id"]),
            event_type=event_type,
            order_id=str(order_id),
            completed=event_type in COMPLETED_EVENTS,
            amount_minor=minor,
            currency=currency,
        )
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, InvalidOperation) as exc:
        raise VendorResponseInvalidError("paypal", "parse_webhook", "unexpected shape") from exc
