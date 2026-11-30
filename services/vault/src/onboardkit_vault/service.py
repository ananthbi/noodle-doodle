"""Vault use cases: tokenize, audited reveal, detokenize-and-forward, crypto-shred.

Plaintext exists only in local variables of these functions. Every reveal/forward/shred attempt
(allowed or not) writes a `reveal_audit` row in the same transaction that decided it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import uuid_utils
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from onboardkit_providers import KybSubject, ProviderError, ScreeningSubject
from onboardkit_providers.protocols import KybProvider, SanctionsProvider
from onboardkit_vault import db
from onboardkit_vault.crypto import (
    DecryptionError,
    KmsAdapter,
    new_key,
    open_sealed,
    seal,
    secret_aad,
    subject_key_aad,
    tenant_key_aad,
    unwrap_key,
    wrap_key,
)

# Which caller may reveal for which purpose (ADR-0010: purpose-bound, audited). Extend deliberately.
REVEAL_PURPOSES: dict[str, frozenset[str]] = {
    "merchant_notification": frozenset({"api", "worker"}),  # e.g. send the claim magic link
    "merchant_self_view": frozenset({"api"}),
    "vendor_submission": frozenset({"worker"}),
}
FORWARD_CALLERS = frozenset({"worker"})
# Crypto-shredding is irreversible. Only the api may ask, from a staff-authorized route (the DSAR
# flow, ADR-0014, is not built yet). The worker never shreds.
SHRED_CALLERS = frozenset({"api"})
SHRED_PURPOSE = "crypto_shred"


class VaultError(Exception):
    def __init__(self, status: int, code: str) -> None:
        self.status = status
        self.code = code
        super().__init__(code)


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScreenParams(_Params):
    entity_type: Literal["person", "company"]
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")


class KybParams(_Params):
    external_id: str = Field(pattern=r"^case_[0-9a-f-]{36}$")
    state: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")


@dataclass(frozen=True)
class ForwardOp:
    purpose: str
    #: Vendor field -> the stored token fields allowed to fill it. A token stored as `tax_id`
    #: can never be sent as `name`.
    sources: dict[str, frozenset[str]]
    required: frozenset[str]
    params: type[_Params]

    @property
    def token_fields(self) -> frozenset[str]:
        return frozenset(self.sources)


FORWARD_OPS: dict[tuple[str, str], ForwardOp] = {
    ("opensanctions", "screen"): ForwardOp(
        "sanctions_screening",
        {
            "name": frozenset({"name", "business_name", "legal_name"}),
            "birth_date": frozenset({"birth_date"}),
        },
        frozenset({"name"}),
        ScreenParams,
    ),
    ("middesk", "verify"): ForwardOp(
        "kyb_verification",
        {
            "legal_name": frozenset({"legal_name", "business_name"}),
            "tin": frozenset({"tax_id", "tin"}),
            "address_line1": frozenset({"address_line1"}),
            "city": frozenset({"city"}),
            "postal_code": frozenset({"postal_code"}),
        },
        frozenset({"legal_name"}),
        KybParams,
    ),
}


def new_token() -> str:
    return f"tok_{uuid_utils.uuid7()}"


class VaultService:
    def __init__(
        self,
        engine: AsyncEngine,
        kms: KmsAdapter,
        *,
        sanctions: SanctionsProvider,
        kyb: KybProvider,
    ) -> None:
        self._engine = engine
        self._kms = kms
        self._sanctions = sanctions
        self._kyb = kyb

    # ------------------------------------------------------------ keys
    async def _tenant_key(self, conn: AsyncConnection, tenant_id: str, version: int) -> bytes:
        row = await db.tenant_key_version(conn, tenant_id, version)
        if row is None or row.wrapped_key is None:
            raise VaultError(410, "tenant_shredded")
        try:
            return await self._kms.unwrap(row.wrapped_key, tenant_key_aad(tenant_id, version))
        except DecryptionError as exc:  # wrong KEK or tampered key row: fail closed, loudly
            raise VaultError(500, "key_unavailable") from exc

    async def _ensure_tenant_key(self, conn: AsyncConnection, tenant_id: str) -> int:
        row = await db.active_tenant_key(conn, tenant_id)
        if row is None:
            wrapped = await self._kms.wrap(new_key(), tenant_key_aad(tenant_id, 1))
            await db.insert_tenant_key(conn, tenant_id, 1, self._kms.kek_id, wrapped)
            row = await db.active_tenant_key(conn, tenant_id)
        if row is None or row.status == "shredded":
            raise VaultError(410, "tenant_shredded")
        return row.version

    async def _data_key(
        self, conn: AsyncConnection, tenant_id: str, subject_id: str, *, create: bool
    ) -> bytes | None:
        """The subject's data key; None if unknown (and not created). Raises 410 once shredded."""
        row = await db.subject_key(conn, tenant_id, subject_id)
        if row is None and create:
            version = await self._ensure_tenant_key(conn, tenant_id)
            tenant_key = await self._tenant_key(conn, tenant_id, version)
            wrapped = wrap_key(
                tenant_key, new_key(), subject_key_aad(tenant_id, subject_id, version)
            )
            await db.insert_subject_key(conn, tenant_id, subject_id, version, wrapped)
            row = await db.subject_key(conn, tenant_id, subject_id)
        if row is None:
            return None
        if row.wrapped_key is None:
            raise VaultError(410, "subject_shredded")
        tenant_key = await self._tenant_key(conn, tenant_id, row.version)
        return unwrap_key(
            tenant_key, row.wrapped_key, subject_key_aad(tenant_id, subject_id, row.version)
        )

    # ------------------------------------------------------------ tokenize
    async def tokenize(self, tenant_id: str, subject_id: str, field: str, value: str) -> str:
        async with db.tenant_tx(self._engine, tenant_id) as conn:
            data_key = await self._data_key(conn, tenant_id, subject_id, create=True)
            assert data_key is not None  # noqa: S101 - create=True always yields a key or raises
            token = new_token()
            nonce, ciphertext = seal(
                data_key, value.encode(), secret_aad(token, tenant_id, subject_id, field)
            )
            await db.insert_secret(
                conn, db.SecretRow(token, subject_id, field, ciphertext, nonce), tenant_id
            )
        return token

    # ------------------------------------------------------------ reveal
    async def _decrypt(
        self, conn: AsyncConnection, tenant_id: str, token: str
    ) -> tuple[db.SecretRow | None, str | None, str]:
        """Return (row, plaintext, outcome) without raising, so the caller can audit first."""
        row = await db.get_secret(conn, tenant_id, token)
        if row is None:
            return None, None, "not_found"
        try:
            data_key = await self._data_key(conn, tenant_id, row.subject_id, create=False)
        except VaultError as exc:
            if exc.status != 410:
                raise
            return row, None, "shredded"
        if data_key is None:  # secret without a subject key: impossible under the FK
            return row, None, "not_found"
        try:
            plaintext = open_sealed(
                data_key,
                row.nonce,
                row.ciphertext,
                secret_aad(token, tenant_id, row.subject_id, row.field),
            )
        except DecryptionError:
            return row, None, "not_found"
        return row, plaintext.decode(), "allowed"

    async def reveal(self, caller: str, tenant_id: str, token: str, purpose: str) -> str:
        async with db.tenant_tx(self._engine, tenant_id) as conn:
            if caller not in REVEAL_PURPOSES.get(purpose, frozenset()):
                await db.append_audit(
                    conn,
                    tenant_id=tenant_id,
                    operation="reveal",
                    purpose=purpose,
                    caller_service=caller,
                    outcome="denied",
                    token=token,
                )
                outcome, value = "denied", None
            else:
                row, value, outcome = await self._decrypt(conn, tenant_id, token)
                await db.append_audit(
                    conn,
                    tenant_id=tenant_id,
                    operation="reveal",
                    purpose=purpose,
                    caller_service=caller,
                    outcome=outcome,
                    token=token,
                    subject_id=row.subject_id if row else None,
                    field=row.field if row else None,
                )
        if value is None:
            raise _outcome_error(outcome)
        return value

    # ------------------------------------------------------------ forward
    async def forward(
        self,
        caller: str,
        tenant_id: str,
        vendor: str,
        operation: str,
        tokens: dict[str, str],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        op = FORWARD_OPS.get((vendor, operation))
        if op is None:
            raise VaultError(422, "forward_not_allowed")
        if not set(tokens) <= op.token_fields or not op.required <= set(tokens):
            raise VaultError(422, "forward_tokens_invalid")
        try:
            parsed = op.params.model_validate(params)
        except ValidationError as exc:
            raise VaultError(422, "forward_params_invalid") from exc

        values: dict[str, str] = {}
        failure: str | None = None
        mismatch = False
        subjects: set[str] = set()
        async with db.tenant_tx(self._engine, tenant_id) as conn:
            for name, token in sorted(tokens.items()):
                if caller not in FORWARD_CALLERS:
                    row, value, outcome = None, None, "denied"
                else:
                    row, value, outcome = await self._decrypt(conn, tenant_id, token)
                if row is not None and value is not None:
                    subjects.add(row.subject_id)
                    # The token must hold the kind of value the vendor field expects, and one
                    # vendor call carries one merchant's values only.
                    if row.field not in op.sources[name] or len(subjects) > 1:
                        value, outcome, mismatch = None, "denied", True
                await db.append_audit(
                    conn,
                    tenant_id=tenant_id,
                    operation="forward",
                    purpose=op.purpose,
                    caller_service=caller,
                    outcome=outcome,
                    token=token,
                    subject_id=row.subject_id if row else None,
                    field=row.field if row else None,
                    vendor=vendor,
                )
                if value is None:
                    failure = failure or outcome
                else:
                    values[name] = value
        if mismatch:
            raise VaultError(422, "forward_tokens_invalid")
        if failure is not None:
            raise _outcome_error(failure)
        # The vendor call happens after commit: no DB transaction is held across the network.
        try:
            if isinstance(parsed, ScreenParams):
                result = await self._sanctions.screen(
                    ScreeningSubject(
                        entity_type=parsed.entity_type,
                        name=values["name"],
                        birth_date=values.get("birth_date"),
                        country=parsed.country,
                    )
                )
                # Sanctions results never carry the M2 KYB/web fields; keep the response shape.
                return result.model_dump(mode="json", exclude={"category_match", "industry_code"})
            assert isinstance(parsed, KybParams)  # noqa: S101 - FORWARD_OPS has two param types
            ref = await self._kyb.verify(
                KybSubject(external_id=parsed.external_id, state=parsed.state, **values)
            )
            return ref.model_dump(mode="json")
        except ProviderError as exc:
            raise VaultError(502, exc.code) from exc
        except ValidationError as exc:  # revealed value doesn't fit the vendor field
            raise VaultError(422, "forward_value_invalid") from exc

    # ------------------------------------------------------------ shred
    async def shred_subject(self, caller: str, tenant_id: str, subject_id: str) -> None:
        async with db.tenant_tx(self._engine, tenant_id) as conn:
            row = await db.subject_key(conn, tenant_id, subject_id)
            if caller not in SHRED_CALLERS:
                outcome = "denied"
            elif row is None:
                outcome = "not_found"
            elif row.status == "shredded":
                outcome = "shredded"
            else:
                await db.shred_subject_key(conn, tenant_id, subject_id)
                outcome = "allowed"
            await db.append_audit(
                conn,
                tenant_id=tenant_id,
                operation="shred_subject",
                purpose=SHRED_PURPOSE,
                caller_service=caller,
                outcome=outcome,
                subject_id=subject_id,
            )
        if outcome == "denied":
            raise VaultError(403, "caller_not_allowed")
        if outcome == "not_found":
            raise VaultError(404, "subject_not_found")

    async def verify_audit(self, tenant_id: str) -> bool:
        async with db.tenant_tx(self._engine, tenant_id) as conn:
            return await db.verify_audit_chain(conn, tenant_id)


def _outcome_error(outcome: str) -> VaultError:
    if outcome == "denied":
        return VaultError(403, "purpose_not_allowed")
    if outcome == "shredded":
        return VaultError(410, "subject_shredded")
    return VaultError(404, "token_not_found")
