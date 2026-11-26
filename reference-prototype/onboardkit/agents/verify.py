"""Verify agent: executes the checks the composed policy requires.

Built-in executors cover sanctions, web presence and business registration. Any other check named
in a pack is treated as a document check automatically, so new regulatory requirements can be
added in YAML. Register a custom executor to automate one.
"""
from __future__ import annotations

from typing import Callable

from ..models import Case, CheckResult
from ..packs import EffectivePolicy, PackRegistry
from ..providers.verification import KybProvider, SanctionsProvider
from .intake import add_signal

Executor = Callable[[Case, EffectivePolicy, PackRegistry], CheckResult]


class VerifyAgent:
    def __init__(self, kyb: KybProvider, sanctions: SanctionsProvider):
        self.kyb, self.sanctions = kyb, sanctions
        self.executors: dict[str, Executor] = {
            "sanctions": lambda c, e, r: self.sanctions.screen(c.profile),
            "web_presence": self._web_presence,
            "business_registration": self._registration,
        }

    def register(self, check: str, executor: Executor) -> None:
        self.executors[check] = executor

    def run(self, case: Case, eff: EffectivePolicy, registry: PackRegistry) -> None:
        case.plan = list(eff.required_checks)
        case.checks = [self._run_one(check, case, eff, registry) for check in eff.required_checks]

    def _run_one(self, check: str, case: Case, eff: EffectivePolicy, registry: PackRegistry) -> CheckResult:
        if check in self.executors:
            return self.executors[check](case, eff, registry)
        return self._document(check, case, registry)

    def _document(self, check: str, case: Case, registry: PackRegistry) -> CheckResult:
        token = case.documents.get(check)
        if token:
            return self.kyb.verify_document(check, token, case.profile)
        return CheckResult(check=check, status="needs_document",
                           detail=registry.document_label(case.profile.region_id, check), source="policy")

    def _registration(self, case: Case, eff: EffectivePolicy, registry: PackRegistry) -> CheckResult:
        if case.documents.get("business_registration"):
            return self._document("business_registration", case, registry)
        result = self.kyb.verify_registration(case.profile)
        if result.status == "review":
            add_signal(case, registry, "kyb_name_mismatch", detail=result.detail, source=result.source)
        if result.status == "needs_document":
            result.detail = registry.document_label(case.profile.region_id, "business_registration")
        return result

    def _web_presence(self, case: Case, eff: EffectivePolicy, registry: PackRegistry) -> CheckResult:
        if case.flags.get("web_presence_found"):
            return CheckResult(check="web_presence", status="pass", detail=f"found {case.profile.web_url}",
                               source="web")
        add_signal(case, registry, "no_web_presence", detail="no website or social page found", source="web")
        return CheckResult(check="web_presence", status="warn", detail="no public presence found", source="web")
