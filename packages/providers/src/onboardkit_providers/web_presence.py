"""`web_presence` check from a fetcher result (prototype behaviour: found -> pass, else warn).

The worker adds the `no_web_presence` signal on `warn`. Page text is never copied into the result.
"""

from __future__ import annotations

from onboardkit_policy import CheckResult
from onboardkit_providers.results import check_result

MIN_TEXT_CHARS = 40


def assess_web_presence(status: int | None, text: str, blocked_reason: str | None) -> CheckResult:
    found = (
        blocked_reason is None
        and status is not None
        and 200 <= status < 300
        and len(text.strip()) >= MIN_TEXT_CHARS
    )
    return check_result("web_presence", "pass" if found else "warn", provider="fetcher")
