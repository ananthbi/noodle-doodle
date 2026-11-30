"""`web_policy_scan` check executor (pack `policy.check_types.<check>`, J4 `refund_policy`). Pure.

The worker fetches the merchant-confirmed site and the pack's `candidate_paths` through the fetcher
(SSRF-guarded, size-capped) and passes the results here. A policy is "found" when at least
`min_term_hits` distinct pack terms appear in any reachable page. Outcomes come from the pack:
`when_found` (pass), `when_missing` (Balaji 2026-11-30: `needs_document`, so a missing refund
policy goes to T3 review) and `when_unreachable`. Page text is never copied into the result.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from onboardkit_policy import CheckResult
from onboardkit_policy.packs import WebPolicyScan
from onboardkit_providers.results import check_result


@dataclass(frozen=True, slots=True)
class FetchedPage:
    status: int | None
    text: str
    blocked_reason: str | None

    @property
    def reachable(self) -> bool:
        return self.blocked_reason is None and self.status is not None and 200 <= self.status < 300


def candidate_urls(site_url: str, scan: WebPolicyScan) -> list[str]:
    """The confirmed URL plus each candidate path on the same origin (no other hosts)."""
    raw = site_url if "://" in site_url else f"https://{site_url}"
    parts = urlsplit(raw)
    urls = [raw]
    for path in scan.candidate_paths:
        url = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
        if url not in urls:
            urls.append(url)
    return urls


def term_hits(text: str, terms: Sequence[str]) -> int:
    """Distinct pack terms present as whole words (case-insensitive)."""
    hay = " ".join(text.lower().split())
    return sum(
        1
        for term in dict.fromkeys(t.lower() for t in terms)
        if re.search(rf"\b{re.escape(term)}\b", hay)
    )


def assess_web_policy(check: str, pages: Sequence[FetchedPage], scan: WebPolicyScan) -> CheckResult:
    reachable = [p for p in pages if p.reachable]
    if not reachable:
        return check_result(
            check, scan.when_unreachable, provider="fetcher", error_code="site_unreachable"
        )
    if any(term_hits(p.text, scan.terms) >= scan.min_term_hits for p in reachable):
        return check_result(check, scan.when_found, provider="fetcher", reason_code="policy_found")
    return check_result(check, scan.when_missing, provider="fetcher", reason_code="policy_missing")
