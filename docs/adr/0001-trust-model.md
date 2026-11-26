# ADR-0001: Trust model: the model proposes, the policy decides

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** PRD §5.3, §9; FR-1.2, FR-3.2, FR-3.3

## Context
Onboarding decisions are regulated (AML/KYB), must be explainable, and under GDPR Art. 22 and the CCPA ADMT
regulations carry rights to human review. LLMs are excellent at understanding messy input but non-deterministic and
vulnerable to prompt injection from attacker-controlled content (merchant websites, documents).

## Options considered
| Option | Pros | Cons |
|---|---|---|
| A. LLM decides tier with a rubric | Flexible, little code | Not reproducible; injection can flip outcomes; hard to audit; regulatory risk |
| B. LLM scores risk, rules threshold it | Some flexibility | Score still model-controlled and injectable; drift; hard to explain |
| **C. LLM extracts typed facts; deterministic policy engine decides; humans own adverse outcomes** | Reproducible, explainable, testable, injection-resistant; aligns with Art. 22 / ADMT | Rules need maintenance (mitigated by packs + simulator, ADR-0002) |

## Recommendation
**Option C.** The LLM's outputs are limited to: typed profile fields, template selection, and analyst-facing summaries
with citations. The policy engine is the only producer of `Decision`. Automation may approve (T1/T2); declines are
human, except hard legal prohibitions (confirmed sanctions, prohibited industry), which still route to a human appeal.
Errors fail closed (→ review).

## Consequences
- Schema design: no decision fields exist in any LLM output schema (structural guarantee, tested).
- Evals gate "0 false auto-approvals" (ADR-0015).
- Analyst capacity must be planned for T3 volume; the policy studio simulator reports analyst FTE.

## Questions for Balaji
1. Comfortable that *no* automated declines (beyond legal prohibitions) is the product stance? It costs analyst time
   but is a strong trust/regulatory story.
