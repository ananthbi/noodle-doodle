"""structlog JSON logging with an ALLOWLIST of fields (ADR-0012, standards §4).

Any key not in the allowlist is replaced by "[redacted]", so new call sites cannot leak message
text,
profile free text, token plaintext or vendor payloads by accident. Values of allowed keys are also
length-capped. Extend `ALLOWED_FIELDS` deliberately, in review.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterable, MutableMapping
from typing import Any, Final

import structlog
from opentelemetry import trace

ALLOWED_FIELDS: Final = frozenset(
    {
        # structlog / runtime
        "event", "level", "timestamp", "logger", "service", "env", "exc_type",
        # correlation
        "trace_id", "span_id", "request_id",
        # http
        "method", "route", "status", "duration_ms", "outcome",
        # ids and codes (never values of PII)
        "tenant_id", "case_id", "merchant_id", "message_id", "event_id", "decision_id",
        "workflow_id", "topic", "vendor", "vendor_event_id", "event_type", "provider",
        "seq", "cursor", "code", "reason", "tier", "status_code", "attempt", "count",
        "principal_kind", "role", "check", "migration", "magic_link",
    }
)  # fmt: skip
REDACTED: Final = "[redacted]"
_MAX_VALUE_LEN: Final = 256


def allowlist_processor(
    allowed: Iterable[str] = ALLOWED_FIELDS,
) -> structlog.types.Processor:
    allowed_set = frozenset(allowed)

    def process(
        _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
    ) -> MutableMapping[str, Any]:
        for key in list(event_dict.keys()):
            if key not in allowed_set:
                event_dict[key] = REDACTED
                continue
            value = event_dict[key]
            if isinstance(value, str) and len(value) > _MAX_VALUE_LEN:
                event_dict[key] = value[:_MAX_VALUE_LEN] + "..."
        return event_dict

    return process


def _add_trace_ids(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
    return event_dict


def _exc_type_only(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Keep the exception class name; drop messages and tracebacks (they can contain PII/SQL)."""
    exc = event_dict.pop("exc_info", None)
    if exc:
        info = sys.exc_info() if exc is True else exc
        if isinstance(info, tuple) and info[0] is not None:
            event_dict["exc_type"] = info[0].__name__
        elif isinstance(info, BaseException):
            event_dict["exc_type"] = type(info).__name__
    return event_dict


def configure_logging(service: str, env: str, level: int = logging.INFO) -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_trace_ids,
            _exc_type_only,
            allowlist_processor(),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    structlog.contextvars.bind_contextvars(service=service, env=env)
    # Silence libraries that log request bodies / SQL parameters at INFO.
    for noisy in ("uvicorn.access", "sqlalchemy.engine", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger
