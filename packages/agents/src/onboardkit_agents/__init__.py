"""OnboardKit agents: typed facts and escalation-only signals, never decisions (ADR-0001).

Public surface (docs/plan/backlog-m0-m1.md, "onboardkit_agents"):
- ``LLMProvider`` / ``OfflineProvider`` / ``AnthropicProvider`` / ``LLMFactory``
- ``IntakeAgent`` -> ``ProfileDraft`` (no decision, tier, score or limit fields)
- ``scan_injection`` / ``fence_untrusted`` / ``redact_pii``
- ``rank_integrations``
- ``ReviewerSummaryAgent``: ``await agent.run(evidence) -> ReviewerSummary`` (advisory; M2)
- ``render_decision_copy`` / ``agent_copy`` (template-only copy, FR-1.7)
"""

from onboardkit_agents.evidence import ReviewEvidence
from onboardkit_agents.faithfulness import score_summary
from onboardkit_agents.heuristics import find_urls
from onboardkit_agents.intake import IntakeAgent, IntakeResult
from onboardkit_agents.integrations import rank_integrations
from onboardkit_agents.knowledge import IntakeKnowledge
from onboardkit_agents.llm import (
    AnthropicProvider,
    CallContext,
    LLMFactory,
    LLMProvider,
    OfflineProvider,
)
from onboardkit_agents.models import (
    FencedContent,
    IntegrationOption,
    IntegrationRecommendation,
    ProfileDraft,
    ProfileExtraction,
)
from onboardkit_agents.reviewer import ReviewerSummaryAgent
from onboardkit_agents.summary import ReviewerSummary, SummaryClaim
from onboardkit_agents.templates import agent_copy, render_decision_copy
from onboardkit_agents.tracing import AgentTrace, CollectingTraceSink, LogTraceSink
from onboardkit_agents.untrusted import fence_untrusted, redact_pii, scan_injection

__all__ = [
    "AgentTrace",
    "AnthropicProvider",
    "CallContext",
    "CollectingTraceSink",
    "FencedContent",
    "IntakeAgent",
    "IntakeKnowledge",
    "IntakeResult",
    "IntegrationOption",
    "IntegrationRecommendation",
    "LLMFactory",
    "LLMProvider",
    "LogTraceSink",
    "OfflineProvider",
    "ProfileDraft",
    "ProfileExtraction",
    "ReviewEvidence",
    "ReviewerSummary",
    "ReviewerSummaryAgent",
    "SummaryClaim",
    "agent_copy",
    "fence_untrusted",
    "find_urls",
    "rank_integrations",
    "redact_pii",
    "render_decision_copy",
    "scan_injection",
    "score_summary",
]
