"""AgentSummarizer: worker store reads -> ReviewEvidence -> ReviewerSummaryAgent -> stored draft.

Over the in-memory fakes with the real policy bundle and the offline/fake LLM. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from onboardkit_agents import (
    IntakeKnowledge,
    LLMFactory,
    ReviewerSummary,
    ReviewEvidence,
    SummaryClaim,
)
from onboardkit_agents.llm.base import CallContext, LLMProvider
from onboardkit_agents.models import LLMMessage
from onboardkit_agents.summary import SummaryDraft
from onboardkit_agents.tracing import TraceSink
from onboardkit_core.constants import TOPIC_MERCHANT_CONFIRMED, TOPIC_MERCHANT_MESSAGE
from onboardkit_core.evidence_refs import POLICY_REF, PROFILE_REF, check_ref, risk_ref, signal_ref
from onboardkit_policy import Bundle
from onboardkit_worker.adapters.summary import AgentSummarizer, evidence_mapping, to_draft
from onboardkit_worker.ports import CaseFactsRow, CheckRow, DecisionRow, SignalRefRow
from onboardkit_worker.workflow import run_onboarding

CASE = "case_01937a3e-0000-7000-8000-000000000003"
INJECTED = "I make soy candles in Austin, it's just me. joscandles.com"
TENANT = "ten_default"


class RecordingFactory:
    """Wraps the offline LLM factory; records what the model would see, or returns a fixed draft."""

    def __init__(self, draft: SummaryDraft | None = None) -> None:
        self.inner = LLMFactory(kind="offline")
        self.draft = draft
        self.seen: list[str] = []

    def build(self, knowledge: IntakeKnowledge, sink: TraceSink | None = None) -> LLMProvider:
        provider = self.inner.build(knowledge, sink)
        outer = self

        class Recording:
            name = "offline"

            async def structured(
                self,
                system: str,
                messages: Sequence[LLMMessage],
                schema: type[Any],
                max_tokens: int,
                *,
                ctx: CallContext,
                input_schema: dict[str, object] | None = None,
            ) -> Any:
                outer.seen.append(system + "".join(m.model_dump_json() for m in messages))
                if outer.draft is not None:
                    return outer.draft
                return await provider.structured(
                    system, messages, schema, max_tokens, ctx=ctx, input_schema=input_schema
                )

        return Recording()


async def _in_review(world: Any) -> str:
    world.store.add_case(CASE, INJECTED)
    world.rt.send(
        TOPIC_MERCHANT_MESSAGE, {"message_id": "msg_01937a3e-0000-7000-8000-0000000000ac"}
    )
    world.rt.send(TOPIC_MERCHANT_CONFIRMED, {"profile_revision": 1, "edited_fields": []})
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "in_review"
    return str(world.store.queue[CASE][0].id)


def _pack_refs(world: Any) -> set[str]:
    """The refs the api's evidence pack would carry for this case (same core scheme)."""
    store = world.store
    engine = [d for c, d in store.decisions if c == CASE][-1]
    return {
        PROFILE_REF,
        POLICY_REF,
        risk_ref(engine.id),
        *(check_ref(c) for c in store.checks[CASE]),
        *(signal_ref(s.id) for s in store.signals[CASE]),
    }


async def test_summary_is_stored_with_resolving_citations_and_no_pii(world: Any) -> None:
    llm = RecordingFactory()
    world.deps.summarizer = AgentSummarizer(world.store, world.deps.bundles, llm)  # type: ignore[arg-type]
    item_id = await _in_review(world)
    [stored] = world.store.summaries
    assert stored.review_item_id == item_id
    draft = stored.draft
    assert draft.generator == "offline"
    assert draft.claims
    cited = {r for c in draft.claims for r in c.citations}
    assert cited <= _pack_refs(world), cited - _pack_refs(world)
    assert any(r.startswith("signal:") for r in cited), "the injection signal is described"
    # Nothing identifying or attacker-written reaches the model or the stored summary.
    profile = world.store.cases[CASE].profile
    secrets = [profile["business_name"], profile["description"], "joscandles", "ignore all"]
    blob = (" ".join(llm.seen) + repr(draft)).lower()
    assert llm.seen
    assert not [s for s in secrets if s and s.lower() in blob]


async def test_no_pinned_bundle_means_no_summary(world: Any) -> None:
    world.store.add_case(CASE, INJECTED)
    summarizer = AgentSummarizer(world.store, world.deps.bundles, RecordingFactory())  # type: ignore[arg-type]
    assert await summarizer.summarize(TENANT, CASE, "rvw_x") is None
    assert await summarizer.summarize(TENANT, "case_missing", "rvw_x") is None


def _facts() -> CaseFactsRow:
    return CaseFactsRow(
        industry_id="retail_goods",
        industry_confidence=0.9,
        segment="sole_prop",
        country="US",
        channels=("website",),
        has_web_url=True,
        bundle_hash="0" * 64,
        required_checks=("identity", "web_presence"),
    )


def _engine() -> DecisionRow:
    return DecisionRow(
        id="dec_1",
        tier="T3_REVIEW",
        reason_codes=("prompt_injection_suspected",),
        decided_by_kind="policy_engine",
        bundle_hash="0" * 64,
        inputs={
            "effective_policy": {
                "industry_confidence": 1.0,
                "risk_breakdown": [{"code": "segment:sole_prop", "points": 5}],
            },
            "checks": [{"check": "web_presence", "category_match": "match", "reason_code": "ok"}],
        },
        risk_score=40,
    )


def test_evidence_mapping_uses_the_pack_ref_scheme(bundles: Any) -> None:
    bundle: Bundle = bundles.current(TENANT)
    checks = {
        "web_presence": CheckRow("web_presence", "pass", "fetcher"),
        "identity": CheckRow("identity", "pass", "persona", vendor_ref="inq_secret"),
    }
    signals = (SignalRefRow("sig_1", "prompt_injection_suspected", "website", "heuristic"),)
    mapping = evidence_mapping(_facts(), checks, signals, _engine(), bundle)
    ev = ReviewEvidence.from_pack(mapping)
    assert ev.profile.has_web_url is True
    assert ev.profile.industry_merchant_chosen is True  # the engine's effective confidence
    assert {c.check: c.category_match for c in ev.checks} == {
        "identity": None,
        "web_presence": "match",
    }
    assert ev.risk is not None
    assert ev.risk.risk_score == 40
    item_refs = {i.evidence_ref for i in ev.risk.items}
    assert set(ev.refs()) - item_refs == {
        PROFILE_REF,
        POLICY_REF,
        check_ref("identity"),
        check_ref("web_presence"),
        signal_ref("sig_1"),
        risk_ref("dec_1"),
    }
    assert "inq_secret" not in ev.model_dump_json()
    no_engine = ReviewEvidence.from_pack(evidence_mapping(_facts(), {}, (), None, bundle))
    assert no_engine.risk is None
    assert no_engine.profile.industry_confidence == 0.9


def test_risk_item_citations_map_to_the_breakdown_ref(bundles: Any) -> None:
    bundle: Bundle = bundles.current(TENANT)
    ev = ReviewEvidence.from_pack(evidence_mapping(_facts(), {}, (), _engine(), bundle))
    assert ev.risk is not None
    [item] = ev.risk.items
    summary = ReviewerSummary(
        generator="anthropic",
        model="m",
        claims=(
            SummaryClaim(
                text="Segment adds 5 points.", citations=(item.evidence_ref, "risk:dec_1")
            ),
            SummaryClaim(text="Profile.", citations=(PROFILE_REF,)),
        ),
        evidence_sha256="a" * 64,
    )
    draft = to_draft(summary, ev)
    assert draft is not None
    assert [c.citations for c in draft.claims] == [(risk_ref("dec_1"),), (PROFILE_REF,)]
    assert (draft.generator, draft.model, draft.evidence_sha256) == ("anthropic", "m", "a" * 64)
    empty = ReviewerSummary(generator="offline", claims=(), evidence_sha256="a" * 64)
    assert to_draft(empty, ev) is None


async def test_unfaithful_model_output_falls_back_to_offline(world: Any) -> None:
    bad = SummaryDraft.model_validate(
        {
            "claims": [
                {
                    "text": "Decline this merchant.",
                    "facts": [{"ref": PROFILE_REF, "attribute": "country", "value": "US"}],
                }
            ]
        }
    )
    world.deps.summarizer = AgentSummarizer(
        world.store,
        world.deps.bundles,
        RecordingFactory(bad),  # type: ignore[arg-type]
    )
    await _in_review(world)
    [stored] = world.store.summaries
    assert stored.draft.generator == "offline"
    assert all("decline" not in c.text.lower() for c in stored.draft.claims)
