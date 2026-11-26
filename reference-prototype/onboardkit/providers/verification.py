"""Verification providers: web presence, sanctions screening and KYB/document checks.

Each is an interface with a mock implementation. Swapping in a real vendor (a KYB API,
a sanctions list provider, a document-verification service) means implementing one class.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Protocol

from ..models import CheckResult, MerchantProfile

FIXTURES = Path(__file__).resolve().parent.parent.parent / "fixtures"


class WebPresenceProvider(Protocol):
    def fetch(self, url: str) -> str | None: ...


class FixtureWebPresence:
    """Serves canned pages from fixtures/sites.json (the sandbox has no network)."""

    def __init__(self, path: Path = FIXTURES / "sites.json"):
        self.sites = json.loads(path.read_text()) if path.exists() else {}

    def fetch(self, url: str) -> str | None:
        key = re.sub(r"^https?://(www\.)?", "", url or "").rstrip("/").lower()
        return self.sites.get(key)


class SanctionsProvider(Protocol):
    def screen(self, profile: MerchantProfile) -> CheckResult: ...


class MockSanctions:
    WATCHLIST = ["volkov trading", "evil corp", "sanctioned holdings"]

    def screen(self, profile: MerchantProfile) -> CheckResult:
        hay = f"{profile.business_name or ''} {profile.description}".lower()
        hit = next((n for n in self.WATCHLIST if n in hay), None)
        if hit:
            return CheckResult(check="sanctions", status="fail", detail=f"watchlist match: {hit}",
                               source="mock-sanctions")
        return CheckResult(check="sanctions", status="pass", detail="no matches", source="mock-sanctions")


class KybProvider(Protocol):
    def verify_registration(self, profile: MerchantProfile) -> CheckResult: ...
    def verify_document(self, check: str, token: str, profile: MerchantProfile) -> CheckResult: ...


class MockKyb:
    def verify_registration(self, profile: MerchantProfile) -> CheckResult:
        name = (profile.business_name or "").lower()
        if "shell" in name:
            return CheckResult(check="business_registration", status="review",
                               detail="registry name does not match trading name", source="mock-kyb")
        return CheckResult(check="business_registration", status="needs_document",
                           detail="registration document required", source="mock-kyb")

    def verify_document(self, check: str, token: str, profile: MerchantProfile) -> CheckResult:
        return CheckResult(check=check, status="pass", detail=f"document verified ({token[:18]}…)",
                           source="mock-kyb")
