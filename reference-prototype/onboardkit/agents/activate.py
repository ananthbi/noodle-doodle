"""Activation agent: finds merchants who stalled and nudges them, with a holdout to measure lift."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..models import Case, Stage


@dataclass
class ActivationConfig:
    stalled_hours: int = 24           # stuck in confirm/verify this long -> resume nudge
    no_sale_days: int = 7             # approved but no first transaction -> setup nudge
    max_nudges: int = 3
    min_hours_between: int = 24
    holdout_pct: int = 20             # % of merchants who never get nudged (control group)


def arm_for(case_id: str, holdout_pct: int) -> str:
    bucket = int(hashlib.sha256(case_id.encode()).hexdigest(), 16) % 100
    return "holdout" if bucket < holdout_pct else "nudge"


class ActivationAgent:
    def __init__(self, config: ActivationConfig | None = None, base_url: str = "http://localhost:8000"):
        self.cfg, self.base_url = config or ActivationConfig(), base_url

    def plan(self, case: Case, now: datetime) -> dict | None:
        idle = now - case.updated_at
        if case.stage in (Stage.CONFIRM, Stage.VERIFY) and idle >= timedelta(hours=self.cfg.stalled_hours):
            missing = case.pending_documents()
            what = f"Just {len(missing)} item(s) left: {', '.join(missing)}." if missing else "You're nearly done."
            return {"type": "resume", "text": f"{what} Pick up where you left off: {self.base_url}/#resume/{case.id}"}
        if case.stage == Stage.AWAITING_FIRST_TXN and idle >= timedelta(days=self.cfg.no_sale_days):
            return {"type": "first_sale", "text": "You're approved but haven't taken a payment yet. "
                    "Merchants who add their payment link to a social bio usually get a first sale within days."}
        return None

    def run(self, cases: list[Case], now: datetime) -> list[dict]:
        actions = []
        for case in cases:
            case.experiment_arm = case.experiment_arm or arm_for(case.id, self.cfg.holdout_pct)
            nudge = self.plan(case, now)
            if not nudge:
                continue
            sent = [n for n in case.nudges if n.get("sent")]
            last = max((datetime.fromisoformat(n["at"]) for n in case.nudges), default=None)
            if len(sent) >= self.cfg.max_nudges or (last and now - last < timedelta(hours=self.cfg.min_hours_between)):
                continue
            record = {**nudge, "at": now.isoformat(), "arm": case.experiment_arm,
                      "sent": case.experiment_arm == "nudge"}
            case.nudges.append(record)
            actions.append({"case_id": case.id, **record})
        return actions
