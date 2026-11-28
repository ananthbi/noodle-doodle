"""Vault internal API request/response bodies (backlog "vault HTTP"). Values are never echoed back
in validation errors (the app replaces FastAPI's default 422 body)."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

UUID7 = r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
TenantId = Annotated[str, Field(pattern=rf"^ten_(default|{UUID7})$")]
SubjectId = Annotated[str, Field(pattern=rf"^mrc_{UUID7}$")]
Token = Annotated[str, Field(pattern=rf"^tok_{UUID7}$")]
FieldName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
Purpose = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TokenizeRequest(_Body):
    tenant_id: TenantId
    subject_id: SubjectId
    field: FieldName
    value: str = Field(min_length=1, max_length=4096, repr=False)


class TokenizeResponse(_Body):
    token: str


class RevealRequest(_Body):
    # tenant_id is an addition to the brief's {token, purpose}: the vault sets the RLS context from
    # it, and the caller must know the tenant (logged in docs/plan/coordination.md).
    tenant_id: TenantId
    token: Token
    purpose: Purpose


class RevealResponse(_Body):
    value: str = Field(repr=False)


class ForwardRequest(_Body):
    tenant_id: TenantId
    vendor: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")]
    operation: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")]
    tokens: dict[str, Token] = Field(max_length=10)
    params: dict[str, Any] = Field(default_factory=dict, max_length=10)


class ForwardResponse(_Body):
    vendor_response: dict[str, Any]
