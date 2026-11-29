# ADR-0001: Trust model: the model proposes, the policy decides

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 (M0–M1), 2026-11-29 (M2) · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 (gap fill, see change log)
- **Deciders:** Balaji (product owner); Claude Code (author)
- **Related:** PRD §5.3, §5.4, §9; FR-1.2, FR-1.3, FR-1.7, FR-3.2, FR-3.3, FR-3.5, FR-4.2; ADR-0002, ADR-0015; decision D6

## Context
Onboarding decisions are regulated (AML/KYB under BSA in the US, PCMLTFA/FINTRAC in Canada), have to be
explainable, and carry rights to human review: the CCPA ADMT regulations (compliance by 2027-01-01), Quebec Law 25
(notice of decisions based exclusively on automated processing), and GDPR Art. 22 if EU merchants are added later.
LLMs understand messy input very well, but they're non-deterministic and vulnerable to prompt injection from
attacker-controlled content (merchant websites, social pages, documents).

## Options considered
| Option | Pros | Cons | Cost | Reversibility |
|---|---|---|---|---|
| A. LLM decides the tier from a rubric | Flexible, little code | Not reproducible; injection can flip outcomes; hard to audit; regulatory risk | Lowest build cost; highest regulatory risk | Hard: decisions already made can't be replayed |
| B. LLM scores risk, rules threshold it | Some flexibility | The score is still model-controlled and injectable; drift; hard to explain | Medium | Medium |
| **C. LLM extracts typed facts; a deterministic policy engine decides; humans own adverse outcomes** | Reproducible, explainable, testable, injection-resistant; fits ADMT/Law 25 | Rules need maintenance (packs + simulator, ADR-0002); analyst time for T3 | Analyst time (sized by the simulator); no infra cost | Easy to relax later (adding automation is additive) |

## Recommendation
**Option C.**

**What the LLM may produce (exhaustive):** typed profile fields; a decision-template ID plus template variables
(FR-1.7); analyst-facing summaries with citations; injection/quality *signals* that can only escalate. The **policy
engine is the only producer of `Decision`**. No LLM output schema contains a tier, score, limit or decision field.
This is a structural guarantee, enforced by a schema test.

**Which facts may move risk.** A fact derived by the LLM affects the decision only if it is
(a) **merchant-confirmed** (FR-1.3: shown back and accepted or edited), or (b) **tool- or vendor-verified**. Model
confidence is monotone: low confidence can push a case *toward* review (`industry_low_confidence`) and never toward
approval.

**Decline protocol (D6).** Automation may approve (T1/T2). Every other adverse outcome is a human's call. The only
automated declines are hard legal prohibitions:
1. **Strong sanctions match**: the vendor match score is at or above the pack's `sanctions.auto_decline_min_score`
   *and* a secondary attribute matches (DOB/country for people, jurisdiction/registration for entities). A score
   between `sanctions.review_min_score` and the auto-decline threshold is a **potential match**: activation is
   blocked and the case goes to T3.
2. **Prohibited industry in the merchant's country**: only when the industry is **merchant-confirmed**. An
   unconfirmed or low-confidence classification goes to T3.

Both automated declines open a **human-reviewed appeal** automatically (target SLA 5 business days, configurable
per pack) and use an approved decision template.

**Fail closed.** Policy errors, vendor errors or timeouts, schema-validation failures and a missing policy version
all go to T3 (review), never approve and never decline. A **failed non-legal check** (e.g. a KYB name mismatch or an
unreadable document) goes to **T3**, not Decline.

**Reproducibility.** Every decision, including an analyst decision after review, is evaluated against the **policy
version pinned to the case** (ADR-0002) and stores its inputs. Replay must reproduce it exactly (FR-3.5).

**Reviewer copilot guardrails.** Suggestions are advisory and labeled as such. The copilot never recommends decline
on an injection signal alone, because a third party can plant text on a merchant's page or social profile.
Analyst-vs-suggestion agreement is logged (FR-4.4) to watch for automation bias.

## Consequences
- Schema tests: no decision fields in any LLM output schema. Property tests: no LLM-only fact can lower the tier
  (make it more permissive).
- The evals gate "0 false auto-approvals" (ADR-0015). A new eval case: an unconfirmed prohibited-industry
  classification must produce T3, not Decline.
- Analyst capacity must cover T3 volume; the studio simulator reports analyst FTE per tenant.
- **Abuse case:** an attacker could plant injections on many sites to flood the review queue. Mitigations: injection
  signals are rate-tracked per domain and per tenant, queue-depth alerts fire, and the queue is prioritized by SLA
  and risk.
- Fixes the prototype's behavior: `policy.py:decide()` auto-declines on any failed check, and
  `decide_after_review()` re-composes from the live registry. Neither carries forward.
- Cost: no infrastructure cost. The cost is analyst time, which the simulator makes visible before each policy
  change.

## Questions for Balaji
1. ~~Is "no automated declines beyond legal prohibitions" the product stance?~~ Answered: yes (D6).
2. Default thresholds for `sanctions.review_min_score` and `sanctions.auto_decline_min_score` will be set during
   vendor setup (ADR-0008) from OpenSanctions scoring guidance. No decision needed now.

## Change log
- 2026-11-26: Gap fill, recommendation unchanged. Defined the decline protocol (D6), the "merchant-confirmed or
  verified" rule for facts, failed non-legal checks → T3, the copilot guardrail, the queue-flooding abuse case,
  pinned-version replay, and added Canadian/Quebec regulation to the context.
- 2026-11-29: Extended to M2 by Balaji. Added the **corroboration rule** (threat model T-L3, decision Q1): an
  industry the AI classified and the merchant confirmed unedited, listed in the pack's
  `policy.corroboration_required_industries` (today `food_beverage`, the nearest neighbour of restricted
  `cbd_nutraceutical`), goes to T3 with `industry_uncorroborated` unless the merchant chose it themselves
  (`industry_confidence` 1.0; model output is capped at 0.99). It applies to T1 and T2 so most-restrictive-wins holds.
  Removing an industry from the list is a loosening that needs platform approval. A website category-match signal
  is a planned second form of corroboration.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Accepted for M2 by Balaji on 2026-11-29, unchanged except the corroboration rule in the change log.
