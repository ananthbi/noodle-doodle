"""Worker-specific configuration: timeouts, polling and paths. Shared settings come from
onboardkit_core."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _f(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw else default


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    packs_dir: Path = Path("packs")
    tenants_dir: Path = Path("tenants")
    health_port: int = 8300

    # Waits (durable; survive restarts and scale-to-zero).
    intake_idle_timeout_s: float = 14 * 24 * 3600
    confirm_poll_initial_s: float = 2.0
    confirm_poll_max_s: float = 300.0
    kyc_timeout_s: float = 24 * 3600
    payment_timeout_s: float = 7 * 24 * 3600
    #: How long the workflow waits for an analyst decision / an appeal decision. The queue item
    #: stays open after a timeout; the workflow then ends in `in_review` / `declined`.
    review_timeout_s: float = 90 * 24 * 3600
    appeal_timeout_s: float = 90 * 24 * 3600
    #: Middesk KYB is asynchronous: re-read the business this many times, this far apart.
    kyb_poll_attempts: int = 6
    kyb_poll_interval_s: float = 600.0

    # Explicit per-step timeouts (seconds).
    db_step_timeout_s: float = 15.0
    intake_step_timeout_s: float = 90.0
    vendor_step_timeout_s: float = 30.0
    fetch_step_timeout_s: float = 15.0

    #: Sandbox test order amount, in minor units (1.00 in the case currency).
    test_payment_minor: int = 100
    #: Max merchant-mentioned URLs fetched per intake turn.
    max_fetch_urls: int = 2

    @classmethod
    def from_env(cls) -> WorkerConfig:
        d = cls()
        return cls(
            packs_dir=Path(os.environ.get("PACKS_DIR", str(d.packs_dir))),
            tenants_dir=Path(os.environ.get("TENANTS_DIR", str(d.tenants_dir))),
            # WORKER_HEALTH_PORT wins; else the image-wide PORT (Platform contract); else 8300.
            health_port=int(
                os.environ.get("WORKER_HEALTH_PORT") or os.environ.get("PORT") or d.health_port
            ),
            intake_idle_timeout_s=_f("WORKER_INTAKE_IDLE_TIMEOUT_S", d.intake_idle_timeout_s),
            kyc_timeout_s=_f("WORKER_KYC_TIMEOUT_S", d.kyc_timeout_s),
            payment_timeout_s=_f("WORKER_PAYMENT_TIMEOUT_S", d.payment_timeout_s),
            review_timeout_s=_f("WORKER_REVIEW_TIMEOUT_S", d.review_timeout_s),
            appeal_timeout_s=_f("WORKER_APPEAL_TIMEOUT_S", d.appeal_timeout_s),
        )
