"""Envelope encryption (ADR-0006, ADR-0016).

    KEK (KmsAdapter: DEV_KEK_B64 locally, KMS later)
     └─ tenant key   (AES-256, wrapped by the KEK)
         └─ subject data key (AES-256, wrapped by the tenant key)
             └─ secret: AES-256-GCM, 96-bit random nonce, AAD "<token>|<tenant>|<subject>|<field>"

Every wrap binds its context in the AAD, so a wrapped key or ciphertext copied to another row (or
tenant) fails authentication instead of decrypting.
"""

from __future__ import annotations

import os
from typing import Protocol, runtime_checkable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12
KEY_BYTES = 32


class DecryptionError(Exception):
    """Authentication failed: wrong key, wrong context (AAD) or tampered data."""


@runtime_checkable
class KmsAdapter(Protocol):
    """Wraps tenant keys. A cloud KMS implementation replaces `LocalKek` in sandbox/prod."""

    @property
    def kek_id(self) -> str: ...

    async def wrap(self, plaintext_key: bytes, aad: bytes) -> bytes: ...

    async def unwrap(self, wrapped_key: bytes, aad: bytes) -> bytes: ...


class LocalKek:
    """KEK held in process memory (DEV_KEK_B64). Local/test/sandbox only; settings refuse prod."""

    kek_id = "dev-local"

    def __init__(self, kek: bytes) -> None:
        if len(kek) != KEY_BYTES:
            raise ValueError("KEK must be 32 bytes")
        self._kek = kek

    async def wrap(self, plaintext_key: bytes, aad: bytes) -> bytes:
        return wrap_key(self._kek, plaintext_key, aad)

    async def unwrap(self, wrapped_key: bytes, aad: bytes) -> bytes:
        return unwrap_key(self._kek, wrapped_key, aad)


def new_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def seal(key: bytes, plaintext: bytes, aad: bytes) -> tuple[bytes, bytes]:
    """Return (nonce, ciphertext||tag)."""
    nonce = os.urandom(NONCE_BYTES)
    return nonce, AESGCM(key).encrypt(nonce, plaintext, aad)


def open_sealed(key: bytes, nonce: bytes, ciphertext: bytes, aad: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise DecryptionError from exc


def wrap_key(wrapping_key: bytes, key: bytes, aad: bytes) -> bytes:
    """nonce || AES-256-GCM(key). Stored in `*_keys.wrapped_key`."""
    nonce, ct = seal(wrapping_key, key, aad)
    return nonce + ct


def unwrap_key(wrapping_key: bytes, wrapped: bytes, aad: bytes) -> bytes:
    if len(wrapped) <= NONCE_BYTES:
        raise DecryptionError
    return open_sealed(wrapping_key, wrapped[:NONCE_BYTES], wrapped[NONCE_BYTES:], aad)


def tenant_key_aad(tenant_id: str, key_version: int) -> bytes:
    return f"tenant_key|{tenant_id}|{key_version}".encode()


def subject_key_aad(tenant_id: str, subject_id: str, tenant_key_version: int) -> bytes:
    return f"subject_key|{tenant_id}|{subject_id}|{tenant_key_version}".encode()


def secret_aad(token: str, tenant_id: str, subject_id: str, field: str) -> bytes:
    """Contract AAD (packages/contracts/db/schema.sql, vault section)."""
    return f"{token}|{tenant_id}|{subject_id}|{field}".encode()
