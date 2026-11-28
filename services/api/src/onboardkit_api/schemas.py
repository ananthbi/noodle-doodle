"""Request/response models mirroring packages/contracts/openapi.yaml (the contract is the source
of truth).

Request models forbid unknown fields (`additionalProperties: false`), so a client cannot smuggle
`tenant_id` or decision fields into a command.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

Segment = Literal["sole_prop", "smb", "enterprise"]
Channel = Literal["social", "in_person", "website", "invoice", "platform", "api"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Money(_Strict):
    amount_minor: Annotated[int, Field(ge=0)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class CreateSessionRequest(_Strict):
    locale: Annotated[str, Field(pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")] = "en-US"


class PostMessageRequest(_Strict):
    text: Annotated[str, Field(min_length=1, max_length=4000)]


class ProfileEdits(_Strict):
    business_name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    description: Annotated[str, Field(max_length=2000)] | None = None
    industry_id: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{1,63}$")] | None = None
    segment: Segment | None = None
    country: Annotated[str, Field(pattern=r"^[A-Z]{2}$")] | None = None
    channels: Annotated[list[Channel], Field(max_length=6)] | None = None
    web_url: Annotated[HttpUrl, Field(max_length=2048)] | None = None
    expected_monthly_volume: Money | None = None

    def as_profile_patch(self) -> dict[str, Any]:
        """Only the fields the merchant actually sent (omitted fields keep the drafted value)."""
        patch = self.model_dump(mode="json", exclude_unset=True)
        channels = patch.get("channels")
        if channels is not None and len(set(channels)) != len(channels):
            raise ValueError("channels must be unique")
        return patch


class ConfirmProfileRequest(_Strict):
    profile_revision: Annotated[int, Field(ge=1)]
    edits: ProfileEdits | None = None


#: Syntactic check only (no DNS, no special-use-domain rejection): the magic link proves ownership.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
EMAIL_PATTERN = rf"^[A-Za-z0-9.!#$%&'*+/=?^_`{{|}}~-]{{1,64}}@{_LABEL}(?:\.{_LABEL})+$"


class ClaimRequest(_Strict):
    email: Annotated[str, Field(max_length=254, pattern=EMAIL_PATTERN)]


class CreateTenantRequest(_Strict):
    slug: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{2,62}$")]
    display_name: Annotated[str, Field(min_length=1, max_length=120)]
