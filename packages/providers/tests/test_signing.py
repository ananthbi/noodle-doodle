from __future__ import annotations

import base64

import pytest
from hypothesis import given
from hypothesis import strategies as st

from onboardkit_providers.settings import DEV_MOCK_WEBHOOK_SECRET
from onboardkit_providers.signing import (
    persona_sign,
    persona_verify,
    standard_webhooks_headers,
    standard_webhooks_sign,
    standard_webhooks_verify,
)

SECRET = "whsec_" + base64.b64encode(b"unit-test-key-0123456789abcdef").decode()
NOW = 1_800_000_000.0
BODY = b'{"id":"WH-1","event_type":"PAYMENT.CAPTURE.COMPLETED"}'


def test_dev_secret_is_valid_whsec() -> None:
    headers = standard_webhooks_headers(DEV_MOCK_WEBHOOK_SECRET, "msg_1", BODY, now=NOW)
    assert standard_webhooks_verify(DEV_MOCK_WEBHOOK_SECRET, headers, BODY, now=NOW)


def test_standard_webhooks_roundtrip_and_case_insensitive_headers() -> None:
    headers = standard_webhooks_headers(SECRET, "msg_1", BODY, now=NOW)
    upper = {k.upper(): v for k, v in headers.items()}
    assert standard_webhooks_verify(SECRET, upper, BODY, now=NOW)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda h, b: (h, b + b" "),  # body tampered
        lambda h, b: ({**h, "webhook-id": "msg_2"}, b),  # id swapped
        lambda h, b: ({**h, "webhook-timestamp": str(int(NOW) + 1)}, b),  # ts swapped
        lambda h, b: ({k: v for k, v in h.items() if k != "webhook-signature"}, b),
        lambda h, b: ({**h, "webhook-timestamp": "not-a-number"}, b),
        lambda h, b: ({**h, "webhook-signature": "v2," + h["webhook-signature"][3:]}, b),
    ],
)
def test_standard_webhooks_rejects_tampering(mutate: object) -> None:
    headers = standard_webhooks_headers(SECRET, "msg_1", BODY, now=NOW)
    h, b = mutate(headers, BODY)  # type: ignore[operator]
    assert not standard_webhooks_verify(SECRET, h, b, now=NOW)


@pytest.mark.parametrize("skew", [-301, 301])
def test_standard_webhooks_replay_window(skew: int) -> None:
    headers = standard_webhooks_headers(SECRET, "msg_1", BODY, now=NOW)
    assert standard_webhooks_verify(SECRET, headers, BODY, now=NOW + 299)
    assert not standard_webhooks_verify(SECRET, headers, BODY, now=NOW + skew)


def test_standard_webhooks_wrong_secret_and_rotation() -> None:
    other = "whsec_" + base64.b64encode(b"another-key-0123456789abcdef!!").decode()
    headers = standard_webhooks_headers(SECRET, "msg_1", BODY, now=NOW)
    assert not standard_webhooks_verify(other, headers, BODY, now=NOW)
    rotated = {
        **headers,
        "webhook-signature": standard_webhooks_sign(other, "msg_1", int(NOW), BODY)
        + " "
        + headers["webhook-signature"],
    }
    assert standard_webhooks_verify(SECRET, rotated, BODY, now=NOW)


def test_standard_webhooks_rejects_bad_secret_format() -> None:
    with pytest.raises(ValueError, match="whsec_"):
        standard_webhooks_sign("whsec_***", "m", 1, BODY)


@given(body=st.binary(max_size=512), flip=st.integers(min_value=0, max_value=511))
def test_standard_webhooks_any_byte_flip_fails(body: bytes, flip: int) -> None:
    headers = standard_webhooks_headers(SECRET, "msg_x", body, now=NOW)
    assert standard_webhooks_verify(SECRET, headers, body, now=NOW)
    if body:
        i = flip % len(body)
        tampered = body[:i] + bytes([body[i] ^ 0x01]) + body[i + 1 :]
        assert not standard_webhooks_verify(SECRET, headers, tampered, now=NOW)


def test_persona_roundtrip_rotation_and_replay() -> None:
    sig = persona_sign("persona-test-secret", int(NOW), BODY)
    assert persona_verify("persona-test-secret", {"Persona-Signature": sig}, BODY, now=NOW)
    old = persona_sign("old-secret", int(NOW), BODY)
    both = {"persona-signature": f"{old} {sig}"}
    assert persona_verify("persona-test-secret", both, BODY, now=NOW)
    assert not persona_verify(
        "persona-test-secret", {"Persona-Signature": sig}, BODY + b"x", now=NOW
    )
    assert not persona_verify(
        "persona-test-secret", {"Persona-Signature": sig}, BODY, now=NOW + 301
    )


@pytest.mark.parametrize("header", ["", "t=abc,v1=00", "v1=deadbeef", "t=1800000000", "garbage"])
def test_persona_rejects_malformed(header: str) -> None:
    assert not persona_verify("s", {"Persona-Signature": header}, BODY, now=NOW)
    assert not persona_verify("s", {}, BODY, now=NOW)
