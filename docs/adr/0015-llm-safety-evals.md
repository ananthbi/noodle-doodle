# ADR-0015: LLM safety and evaluation

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** ADR-0001; standards §3 (LLM and agent security)

## Context
Agents read attacker-controlled content and talk to the public. OWASP now publishes a Top 10 for LLM Applications and
a Top 10 for Agentic Applications (tool misuse, goal hijacking, privilege abuse, among others).

## Options considered
| Option | Pros | Cons |
|---|---|---|
| A. Prompt hardening only | Cheap | Insufficient; untestable |
| **B. Defense in depth: no decision tools (ADR-0001) + fenced untrusted content + heuristic and model-based injection detection → risk signal + schema-validated outputs with deterministic fallback + per-session budgets + PII redaction + evals and red-team in CI + online monitoring** | Measurable; aligns with OWASP guidance; strong interview narrative | Ongoing eval maintenance |
| C. Third-party guardrail product | Faster | Cost; less to show; still needs evals |

## Recommendation
**Option B.** Eval suites: golden onboarding set (≥ 100 synthetic merchants across all packs), red-team set (≥ 50
attacks), reviewer-summary faithfulness set (citations must resolve to evidence). Gates: 0 false auto-approvals; ≥ 90%
industry accuracy; 100% injection neutralization; summary faithfulness ≥ 95%. Model/prompt changes require an eval
report in the PR. A shadow mode compares new prompts/models on recorded (synthetic) traffic before rollout.

## Questions for Balaji
None blocking.
