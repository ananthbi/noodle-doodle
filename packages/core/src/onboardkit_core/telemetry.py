"""OpenTelemetry setup (ADR-0012). Export is enabled only when OTEL_EXPORTER_OTLP_ENDPOINT is set.

Spans must never carry PII: attributes are ids, codes, counts and durations only.
"""

from __future__ import annotations

from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

_configured = False


def setup_telemetry(service_name: str, env: str, otlp_endpoint: str | None) -> bool:
    """Install tracer and meter providers once per process. Returns True when exporting."""
    global _configured
    if _configured:
        return otlp_endpoint is not None
    resource = Resource.create(
        {
            "service.name": service_name,
            "deployment.environment": env,
            "service.namespace": "onboardkit",
        }
    )
    tracer_provider = TracerProvider(resource=resource)
    readers = []
    if otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        base = otlp_endpoint.rstrip("/")
        tracer_provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces"))
        )
        readers.append(
            PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=f"{base}/v1/metrics"))
        )
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=readers))
    _configured = True
    return otlp_endpoint is not None
