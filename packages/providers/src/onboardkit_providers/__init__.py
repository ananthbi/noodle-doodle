"""OnboardKit vendor providers (Vault/Fetcher/Providers lane).

Protocols, real sandbox adapters (Persona, OpenSanctions, Middesk, PayPal), deterministic
mocks and the mock vendor server (`onboardkit_providers.mockserver`). Select implementations
with `build_providers()`.
"""

from onboardkit_providers.errors import (
    CircuitOpenError,
    NotFinalError,
    ProviderError,
    VendorRejectedError,
    VendorResponseInvalidError,
    VendorTimeoutError,
    VendorUnavailableError,
)
from onboardkit_providers.factory import (
    ALL_CAPABILITIES,
    Capability,
    ProviderConfigError,
    Providers,
    build_providers,
)
from onboardkit_providers.models import (
    InquiryRef,
    KybRef,
    KybSubject,
    KycWebhookEvent,
    PaymentArtifact,
    PaymentWebhookEvent,
    ScreeningSubject,
)
from onboardkit_providers.protocols import (
    KybProvider,
    KycProvider,
    PaymentsProvider,
    SanctionsProvider,
)
from onboardkit_providers.settings import ProviderSettings
from onboardkit_providers.web_presence import assess_web_presence

__all__ = [
    "ALL_CAPABILITIES",
    "Capability",
    "CircuitOpenError",
    "InquiryRef",
    "KybProvider",
    "KybRef",
    "KybSubject",
    "KycProvider",
    "KycWebhookEvent",
    "NotFinalError",
    "PaymentArtifact",
    "PaymentWebhookEvent",
    "PaymentsProvider",
    "ProviderConfigError",
    "ProviderError",
    "ProviderSettings",
    "Providers",
    "SanctionsProvider",
    "ScreeningSubject",
    "VendorRejectedError",
    "VendorResponseInvalidError",
    "VendorTimeoutError",
    "VendorUnavailableError",
    "assess_web_presence",
    "build_providers",
]
