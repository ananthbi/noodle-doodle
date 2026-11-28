"""structlog JSON with a log-field allowlist + OTel tracing/metrics (OTLP/HTTP when configured)."""

from __future__ import annotations

import logging
import os
from collections.abc import MutableMapping
from typing import Any

import structlog
from fastapi import FastAPI
from opentelemetry import metrics, trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

ALLOWED_LOG_FIELDS = frozenset(
    {
        "event", "level", "timestamp", "service", "outcome", "blocked_reason", "status", "bytes",
        "duration_ms", "caller", "truncated", "redirects", "trace_id", "offline",
    }
)  # fmt: skip

tracer = trace.get_tracer("onboardkit_fetcher")
_meter = metrics.get_meter("onboardkit_fetcher")
fetch_counter = _meter.create_counter("onboardkit.fetcher.fetches", unit="{fetch}")
fetch_duration = _meter.create_histogram("onboardkit.fetcher.fetch.duration", unit="ms")
fetch_bytes = _meter.create_histogram("onboardkit.fetcher.fetch.bytes", unit="By")


def _allowlist(_: Any, __: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    for key in [k for k in event if k not in ALLOWED_LOG_FIELDS]:
        event.pop(key)
    return event


def configure_logging() -> None:
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _allowlist,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        cache_logger_on_first_use=True,
    )


def configure_tracing(app: FastAPI, service_name: str) -> None:
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint:  # pragma: no cover - exercised in compose/CI, not unit tests
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz")
