"""Provider error hierarchy. Messages carry codes and ids only, never vendor payloads or PII."""

from __future__ import annotations


class ProviderError(Exception):
    """Base class. `code` is a stable snake_case value suitable for `CheckResult.error_code`."""

    code = "vendor_error"

    def __init__(self, vendor: str, operation: str, detail: str = "") -> None:
        self.vendor = vendor
        self.operation = operation
        super().__init__(f"{vendor}.{operation}: {self.code}{' ' + detail if detail else ''}")


class VendorTimeoutError(ProviderError):
    code = "vendor_timeout"


class VendorUnavailableError(ProviderError):
    """Retries exhausted on 5xx / 429 / transport errors."""

    code = "vendor_unavailable"


class CircuitOpenError(ProviderError):
    code = "vendor_circuit_open"


class VendorRejectedError(ProviderError):
    """Non-retryable 4xx (bad credentials, validation error)."""

    code = "vendor_rejected"


class VendorResponseInvalidError(ProviderError):
    """The vendor answered 2xx with a body we cannot interpret."""

    code = "vendor_response_invalid"


class NotFinalError(ProviderError):
    """The vendor object exists but is not terminal yet (poll again or wait for the webhook)."""

    code = "vendor_result_pending"
