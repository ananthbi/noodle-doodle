"""Intake agent: turns free text plus the merchant's public pages into a structured draft profile."""
from __future__ import annotations

import re

from ..models import Case, Segment, Signal
from ..packs import PackRegistry
from ..providers.llm import LLMProvider
from ..providers.verification import WebPresenceProvider
from ..security import PiiVault, scan_for_injection, wrap_untrusted

URL_RX = re.compile(r"(https?://\S+|(?:www\.)?[a-z0-9-]+\.(?:com|io|de|co\.uk|ca|shop|store)(?:/\S*)?"
                    r"|instagram\.com/\S+)", re.I)


def add_signal(case: Case, registry: PackRegistry, code: str, detail: str = "", source: str = "") -> None:
    if any(s.code == code for s in case.signals):
        return
    weight = registry.policy.signal_weights.get(code, 0)
    case.signals.append(Signal(code=code, weight=weight, detail=detail, source=source))


class IntakeAgent:
    def __init__(self, llm: LLMProvider, web: WebPresenceProvider, vault: PiiVault):
        self.llm, self.web, self.vault = llm, web, vault

    def run(self, case: Case, merchant_text: str, registry: PackRegistry) -> None:
        # Re-running intake (e.g. after a correction) recomputes understanding-based signals,
        # but an injection attempt, once seen, stays on the case for the reviewer.
        case.signals = [s for s in case.signals if s.code == "prompt_injection_suspected"]
        pages: list[str] = []
        fetched_any = False
        for url in URL_RX.findall(merchant_text):
            content = self.web.fetch(url)
            if content is None:
                continue
            fetched_any = True
            hits = scan_for_injection(content)
            if hits:
                add_signal(case, registry, "prompt_injection_suspected",
                           detail=f"found on {url}: '{hits[0]}'", source=url)
            pages.append(wrap_untrusted(content, url))
        case.flags["web_presence_found"] = fetched_any

        # The model sees redacted merchant text and fenced page content, never raw PII.
        profile = self.llm.extract_profile(self.vault.redact(merchant_text), pages, registry)
        # Preserve anything the merchant explicitly set earlier.
        for field, value in case.flags.get("merchant_set", {}).items():
            setattr(profile, field, Segment(value) if field == "segment" else value)
        case.profile = profile

        if profile.industry_confidence < 0.6:
            add_signal(case, registry, "industry_low_confidence",
                       detail=f"best guess '{profile.industry_id}' at {profile.industry_confidence:.0%}",
                       source=self.llm.name)
        if (profile.expected_monthly_volume or 0) > 50_000 and profile.segment != Segment.ENTERPRISE:
            add_signal(case, registry, "high_volume_new_merchant",
                       detail=f"expects {profile.expected_monthly_volume:,.0f}/month", source="merchant")
