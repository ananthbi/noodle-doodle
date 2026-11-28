"""Request body handling: size caps (413), media type (415), JSON parsing (400) and validation
(422).

Bodies are parsed here rather than by FastAPI so the status codes match the contract exactly and
validation errors never echo input values.
"""

from __future__ import annotations

import json
from typing import Final

from fastapi import Request
from pydantic import BaseModel, ValidationError

from onboardkit_api.problems import FieldError, ProblemError, pydantic_pointer

COMMAND_BODY_LIMIT: Final = 64 * 1024
WEBHOOK_BODY_LIMIT: Final = 256 * 1024


async def read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                raise ProblemError("payload_too_large")
        except ValueError as exc:
            raise ProblemError("malformed_request") from exc
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise ProblemError("payload_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


def is_json_media_type(content_type: str | None) -> bool:
    if not content_type:
        return False
    media = content_type.split(";", 1)[0].strip().lower()
    return media == "application/json" or (
        media.startswith("application/") and media.endswith("+json")
    )


def require_json(request: Request) -> None:
    if not is_json_media_type(request.headers.get("content-type")):
        raise ProblemError("unsupported_media_type")


def parse_json_object(body: bytes) -> object:
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ProblemError("malformed_request", detail="Body is not valid JSON") from exc


def validate_model[M: BaseModel](model: type[M], data: object) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = [
            FieldError(pydantic_pointer(err["loc"]), str(err["msg"]))
            for err in exc.errors(include_url=False, include_input=False, include_context=False)
        ]
        raise ProblemError("validation_failed", errors=errors) from exc


async def parse_command[M: BaseModel](request: Request, model: type[M]) -> tuple[M, bytes]:
    """Required JSON body -> (model, raw bytes for the idempotency fingerprint)."""
    body = await read_body(request, COMMAND_BODY_LIMIT)
    require_json(request)
    return validate_model(model, parse_json_object(body)), body


async def parse_optional_command[M: BaseModel](request: Request, model: type[M]) -> tuple[M, bytes]:
    """Optional JSON body: empty means `model()` defaults."""
    body = await read_body(request, COMMAND_BODY_LIMIT)
    if not body.strip():
        return validate_model(model, {}), body
    require_json(request)
    return validate_model(model, parse_json_object(body)), body
