"""Typed views of DBOS ``send`` payloads (topics and shapes from ``onboardkit_core.constants``).

Payloads carry ids, codes and numbers only. Anything malformed parses to ``None`` and is ignored:
the workflow keeps waiting rather than acting on input it does not understand.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class MerchantMessage(_Payload):
    message_id: Annotated[str, Field(pattern=r"^msg_[0-9a-f-]{36}$")]


class MerchantConfirmed(_Payload):
    profile_revision: Annotated[int, Field(ge=1)]
    edited_fields: tuple[str, ...] = ()


class PaymentCompleted(_Payload):
    provider: str
    order_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    vendor_event_id: str
    amount_minor: int | None = None
    currency: str | None = None


class KycUpdated(_Payload):
    provider: str
    inquiry_id: str
    vendor_event_id: str
    event_name: str
    status: str | None = None

    @property
    def is_terminal(self) -> bool:
        terminal = {"completed", "approved", "declined", "failed", "needs_review", "expired"}
        return (self.status or "").lower() in terminal or self.event_name.endswith(
            (".completed", ".approved", ".declined", ".failed", ".marked-for-review", ".expired")
        )


_DEC = r"^dec_[0-9a-f-]{36}$"


class ReviewDecided(_Payload):
    """An analyst decided the case's T3 review item (the api committed the decision first)."""

    decision_id: Annotated[str, Field(pattern=_DEC)]
    outcome: Literal["approve", "decline"]
    review_item_id: Annotated[str, Field(pattern=r"^rvw_[0-9a-f-]{36}$")]


class AppealDecided(_Payload):
    """A senior analyst decided the case's appeal (the api committed the decision first)."""

    decision_id: Annotated[str, Field(pattern=_DEC)]
    outcome: Literal["upheld", "overturned"]
    appeal_id: Annotated[str, Field(pattern=r"^apl_[0-9a-f-]{36}$")]


def parse[P: _Payload](model: type[P], raw: Any) -> P | None:
    if raw is None:
        return None
    try:
        return model.model_validate(raw)
    except ValidationError:
        return None
