"""Onboarding orchestrator: owns the plan and state for each case and delegates to agents.

Stage machine:
  confirm -> verify -> (tier1/2) awaiting_first_txn -> live
                    -> (tier3) in_review -> analyst approves -> awaiting_first_txn
                    -> declined
  confirm -> unsupported_region (no pack for the merchant's market)
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from .agents import ActivationAgent, IntakeAgent, IntegrateAgent, VerifyAgent
from .models import Case, Segment, Stage, Tier, utcnow
from .packs import PackRegistry
from .policy import decide, decide_after_review
from .providers import FixtureWebPresence, MockKyb, MockSanctions, default_llm, default_payments
from .security import PiiVault
from .store import AuditLog, CaseStore, Database

YES = re.compile(r"^\s*(y|yes|yep|yeah|correct|looks good|that'?s right|right|confirm(ed)?)\b", re.I)
SETTABLE = {"region_id", "segment", "industry_id", "business_name"}


class Orchestrator:
    def __init__(self, registry: PackRegistry | None = None, db_path: str = ":memory:", llm=None,
                 web=None, kyb=None, sanctions=None, payments=None, vault: PiiVault | None = None):
        self.registry = registry or PackRegistry.load()
        self.db = Database(db_path)
        self.vault = vault or PiiVault()
        self.cases = CaseStore(self.db)
        self.audit = AuditLog(self.db, self.vault)
        self.llm = llm or default_llm()
        self.payments = payments or default_payments()
        self.intake = IntakeAgent(self.llm, web or FixtureWebPresence(), self.vault)
        self.verify = VerifyAgent(kyb or MockKyb(), sanctions or MockSanctions())
        self.integrate = IntegrateAgent(self.payments)
        self.activation = ActivationAgent()

    # ------------------------------------------------------------------ public API
    def start(self, text: str) -> Case:
        case = Case(id="mo_" + uuid.uuid4().hex[:10])
        case.say("merchant", self.vault.redact(text))
        case.flags["intake_text"] = self.vault.redact(text)
        self.intake.run(case, text, self.registry)
        self._audit(case, "agent:intake", "profile_drafted", {"profile": case.profile.model_dump(),
                    "signals": [s.model_dump() for s in case.signals], "llm": self.llm.name})
        self._prompt_confirm(case)
        return self._save(case)

    def handle(self, case_id: str, message: str | None = None, action: dict[str, Any] | None = None) -> Case:
        case = self._get(case_id)
        if message:
            case.say("merchant", self.vault.redact(message))
        action = action or ({"type": "confirm"} if message and YES.match(message) else
                            {"type": "correct", "text": message} if message else {})
        kind = action.get("type")

        if case.stage == Stage.CONFIRM:
            if kind == "confirm":
                self._after_confirm(case)
            elif kind == "set" and action.get("field") in SETTABLE:
                case.flags.setdefault("merchant_set", {})[action["field"]] = action["value"]
                setattr(case.profile, action["field"],
                        Segment(action["value"]) if action["field"] == "segment" else action["value"])
                self._prompt_confirm(case)
            elif kind == "correct":
                case.flags["intake_text"] = case.flags.get("intake_text", "") + "\n" + action["text"]
                self.intake.run(case, case.flags["intake_text"], self.registry)
                self._audit(case, "agent:intake", "profile_revised", {"profile": case.profile.model_dump()})
                self._prompt_confirm(case)
        elif case.stage == Stage.VERIFY and kind == "provide_documents":
            for check, value in (action.get("documents") or {}).items():
                if check in case.pending_documents() and str(value).strip():
                    case.documents[check] = self.vault.tokenize(check, str(value).strip())
            self._audit(case, "merchant", "documents_provided", {"checks": sorted(case.documents)})
            self._verify_and_decide(case)
        elif case.stage == Stage.AWAITING_FIRST_TXN and kind == "simulate_payment":
            event = self.payments.simulate_payment(case.integration["test_link"]["id"])
            self._on_payment(case, event)
        else:
            case.say("agent", self._help_for_stage(case))
        return self._save(case)

    def on_webhook(self, case_id: str, event: dict) -> Case:
        """Entry point for real payment webhooks (e.g. a sandbox order being captured)."""
        case = self._get(case_id)
        self._on_payment(case, event)
        return self._save(case)

    def review(self, case_id: str, approve: bool, analyst: str, note: str) -> Case:
        case = self._get(case_id)
        if case.stage != Stage.IN_REVIEW:
            raise ValueError(f"case {case_id} is not in review (stage={case.stage.value})")
        if not analyst.strip():
            raise ValueError("analyst identity is required")
        eff = self.registry.compose(case.profile)
        case.decision = decide_after_review(eff, approve, analyst, note, case.decision)
        case.review = {"analyst": analyst, "approve": approve, "note": note, "at": utcnow().isoformat()}
        self._audit(case, f"analyst:{analyst}", "review_decision", case.review)
        if approve:
            case.say("agent", "Good news: your account was approved after review. "
                     f"Starting limit {self._money(case)} per month while we get to know your business.")
            self._integrate(case, eff)
        else:
            case.stage = Stage.DECLINED
            case.say("agent", "We weren't able to approve your account. You'll get an email explaining "
                     "the reason and how to appeal.")
        return self._save(case)

    def evidence_pack(self, case_id: str) -> dict:
        case = self._get(case_id)
        eff = self.registry.compose(case.profile)
        return {
            "case_id": case.id, "business": case.profile.business_name, "profile": case.profile.model_dump(),
            "policy": {"region": eff.region.name if eff else None, "industry": eff.industry.name if eff else None,
                       "segment": eff.segment.name if eff else None, "version": self.registry.version,
                       "risk_breakdown": eff.risk_breakdown if eff else {}},
            "decision": case.decision.model_dump() if case.decision else None,
            "checks": [c.model_dump() for c in case.checks],
            "signals": [s.model_dump() for s in case.signals],
            "documents": {k: self.vault.masked(v) for k, v in case.documents.items()},
            "suggested_action": self._suggest(case),
            "sla_hours": self.registry.policy.review_sla_hours,
            "audit": self.audit.entries(case.id),
        }

    def run_activation(self, now=None) -> list[dict]:
        cases = self.cases.all()
        actions = self.activation.run(cases, now or utcnow())
        for c in cases:
            self.cases.save(c)
        for a in actions:
            self.audit.append(a["case_id"], "agent:activation", "nudge_planned", a)
        return actions

    def set_registry(self, registry: PackRegistry, approver: str, proposal_title: str) -> None:
        old = self.registry.version
        self.registry = registry
        self.audit.append("-", f"approver:{approver}", "policy_applied",
                          {"from": old, "to": registry.version, "title": proposal_title})

    # ------------------------------------------------------------------ internals
    def _after_confirm(self, case: Case) -> None:
        eff = self.registry.compose(case.profile)
        if eff is None:
            if not case.flags.get("asked_region"):
                case.flags["asked_region"] = True
                case.say("agent", "Which country is your business registered in?")
                return
            case.stage = Stage.UNSUPPORTED
            case.say("agent", "Thanks! We don't support businesses in your country yet. You're on the "
                     "waitlist, and we'll email you the day we launch there.")
            self._audit(case, "agent:orchestrator", "unsupported_region", {"profile": case.profile.model_dump()})
            return
        case.stage = Stage.VERIFY
        self._audit(case, "merchant", "profile_confirmed", {"profile": case.profile.model_dump()})
        self._verify_and_decide(case)

    def _verify_and_decide(self, case: Case) -> None:
        eff = self.registry.compose(case.profile)
        self.verify.run(case, eff, self.registry)
        self._audit(case, "agent:verify", "checks_run", {"checks": [c.model_dump() for c in case.checks]})
        pending = case.pending_documents()
        if pending:
            items = "\n".join(f"• {self.registry.document_label(case.profile.region_id, c)}" for c in pending)
            done = len(case.checks) - len(pending)
            case.say("agent", f"{done} of {len(case.checks)} checks are done. To finish, I need:\n{items}")
            return
        case.decision = decide(self.registry, eff, case.checks, case.signals)
        self._audit(case, "policy_engine", "decision", case.decision.model_dump())
        tier = case.decision.tier
        if tier in (Tier.AUTO_APPROVE, Tier.CONDITIONAL):
            extra = (" A few conditions apply while you're new: " + "; ".join(case.decision.conditions) + "."
                     if tier == Tier.CONDITIONAL else "")
            case.say("agent", f"You're approved, with a starting limit of {self._money(case)} per month.{extra}")
            self._integrate(case, eff)
        elif tier == Tier.REVIEW:
            case.stage = Stage.IN_REVIEW
            case.say("agent", "Thanks, everything's submitted. A specialist will review your account, "
                     f"usually within {self.registry.policy.review_sla_hours} hours. I'll email you as soon "
                     "as there's a decision; there's nothing else you need to do.")
        else:
            case.stage = Stage.DECLINED
            case.say("agent", "We can't offer an account for this business. You'll get an email with "
                     "the reason and how to appeal.")

    def _integrate(self, case: Case, eff) -> None:
        case.integration = self.integrate.run(case, eff, self.registry)
        case.stage = Stage.AWAITING_FIRST_TXN
        rec = case.integration["recommended"]
        first = rec[0]
        alts = ", ".join(o["name"] for o in rec[1:])
        case.say("agent", f"Best way for you to get paid: {first['name']} ({first['effort'].lower()}, "
                 f"live in about {first['time_to_live']}). Also good: {alts}.\n"
                 f"Let's prove it works: send yourself a test payment at {case.integration['test_link']['url']}")
        self._audit(case, "agent:integrate", "integration_recommended",
                    {"primary": case.integration["primary"], "link": case.integration["test_link"]["id"]})

    def _on_payment(self, case: Case, event: dict) -> None:
        case.stage = Stage.LIVE
        case.first_txn_at = utcnow()
        minutes = (case.first_txn_at - case.created_at).total_seconds() / 60
        case.flags["minutes_to_first_txn"] = round(minutes, 2)
        case.say("agent", f"Payment received. You're live! (Signup to first payment: {minutes:.1f} minutes.)")
        self._audit(case, "payments", "first_transaction", event)

    def _prompt_confirm(self, case: Case) -> None:
        p = case.profile
        ind = self.registry.industries.get(p.industry_id or "")
        reg = self.registry.regions.get(p.region_id or "")
        lines = [f"Business: {p.business_name or 'not sure yet'}",
                 f"Industry: {ind.name if ind else 'not sure yet'}",
                 f"Type: {self.registry.segments[p.segment.value].name if p.segment else 'not sure yet'}",
                 f"Country: {reg.name if reg else 'not sure yet'}",
                 f"Where you sell: {', '.join(p.channels) or 'not sure yet'}"]
        case.say("agent", "Here's what I understood:\n" + "\n".join(lines)
                 + "\nIs that right? Reply 'yes', or tell me what to fix.")

    def _help_for_stage(self, case: Case) -> str:
        return {
            Stage.VERIFY: "I'm still waiting on: " + ", ".join(case.pending_documents()),
            Stage.IN_REVIEW: "Your account is with a specialist. I'll let you know as soon as there's a decision.",
            Stage.AWAITING_FIRST_TXN: "Send a test payment to your link to finish setup.",
            Stage.LIVE: "You're live. Anything else I can help with?",
        }.get(case.stage, "This application is closed.")

    def _suggest(self, case: Case) -> str:
        codes = {s.code for s in case.signals}
        if "prompt_injection_suspected" in codes:
            return "Decline or request more information: the merchant's site tried to manipulate automated review."
        if case.decision and case.decision.risk_score > 80:
            return "Lean decline: risk score far above threshold."
        return "Lean approve with tier-2 conditions if supporting documents check out."

    def _money(self, case: Case) -> str:
        d = case.decision
        return f"{d.currency} {d.monthly_limit:,.0f}" if d and d.monthly_limit else "n/a"

    def _audit(self, case: Case, actor: str, action: str, payload: dict) -> None:
        self.audit.append(case.id, actor, action, payload)

    def _get(self, case_id: str) -> Case:
        case = self.cases.get(case_id)
        if not case:
            raise KeyError(case_id)
        return case

    def _save(self, case: Case) -> Case:
        case.updated_at = utcnow()
        self.cases.save(case)
        return case
