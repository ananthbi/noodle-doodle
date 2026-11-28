"""OTel instruments for vendor calls. Attributes are vendor/operation/status codes only."""

from __future__ import annotations

from opentelemetry import metrics, trace

tracer = trace.get_tracer("onboardkit_providers")
_meter = metrics.get_meter("onboardkit_providers")

vendor_requests = _meter.create_counter(
    "onboardkit.vendor.requests",
    unit="{request}",
    description="Vendor HTTP attempts by vendor, operation and outcome",
)
vendor_duration = _meter.create_histogram(
    "onboardkit.vendor.request.duration",
    unit="ms",
    description="Vendor HTTP attempt latency",
)
webhook_verifications = _meter.create_counter(
    "onboardkit.vendor.webhook.verifications",
    unit="{webhook}",
    description="Inbound webhook signature verifications by vendor and result",
)
