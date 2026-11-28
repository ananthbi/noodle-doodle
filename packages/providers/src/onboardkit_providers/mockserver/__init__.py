"""Mock vendor server. Run with `python -m onboardkit_providers.mockserver` (port 8900)."""

from onboardkit_providers.mockserver.app import MockServerSettings, create_app

__all__ = ["MockServerSettings", "create_app"]
