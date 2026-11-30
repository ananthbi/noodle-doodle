# M2 backlog: risk paths (draft for Balaji's approval)

Status: draft, 2026-11-29. Gate: ADRs 0001–0013, 0015 and 0016 are accepted for M2 (docs/adr/README.md). ADR-0014
(privacy, M4) stays Proposed, so nothing here builds DSAR, retention jobs or ADMT notices.

## Status (2026-11-30)
Contracts, backend, agents/evals and frontend lanes are merged on `sandbox`, plus the integration pass below.

**Built**
- Contracts (1–3): reviewer and appeal OpenAPI, CloudEvents, `0002_review_appeals`, pack schema. Appeal text follows
  Balaji's 2026-11-30 decision: every decline (automated or analyst) is appealable once, decided by a
  `senior_analyst` who did not make the appealed decision.
- Backend (4–9): reviewer queue, evidence pack, assignment, analyst decisions against the pinned bundle, four-eyes
  (P1), appeals with the business-day SLA, workflow resume, CA hosted KYB (Persona, with `agent.business_action`
  chat copy), Middesk NAICS corroboration, `refund_policy` executor. Staff tenancy from IdP `org_id`
  (`STAFF_ORG_TENANTS`); the dev token's `tid` is trusted only in local/test.
- Agents and evals (11–13): ADR-0015 golden, red-team and faithfulness suites with CI gates; the reviewer summary
  agent is wired into the worker (`AgentSummarizer`), citing refs from the shared `onboardkit_core.evidence_refs`
  scheme, with no PII read or sent.
- Frontend (14–15): reviewer console at `/review` (dev staff sign-in for `ten_default` in local/test, ENV-gated in
  compose), merchant review, conditions, appeal and waitlist views, web-only Playwright journeys with the API
  stubbed.

**Remaining**
- Task 10: the worker does not yet compute `web_presence.category_match` (the policy side exists; the pack keeps
  `web_category_match.enabled: false`).
- QA (16–17), next: full-stack Playwright journeys J2, J3, J4, J5 and J9 in `tests/e2e` against compose (only J1
  runs there today), authz matrix for analyst roles end to end, ZAP API scan of the reviewer endpoints, k6 within
  SLO.
- Security (18), next: threat model and security review of the reviewer surface and appeal flow; privacy review of
  the evidence pack and the summary agent's inputs.
- The integration test for the worker's summary store reads needs CI Postgres (not run locally).

## Exit criteria (PRD §11)
- Playwright journeys J2, J3, J4, J5 and J9 green in `e2e.yml`, J1 still green.
- Eval gates (ADR-0015) run in CI and block merges: 0 false auto-approvals, ≥ 90% industry accuracy, 100% injection
  neutralization, ≥ 95% reviewer-summary faithfulness.
- OWASP ZAP baseline and API scans clean, including the new reviewer endpoints.
- Threat model updated for the reviewer surface (new entry points, analyst roles, appeal flow).

## What the journeys need

| Journey | Expected outcome | Missing today |
|---|---|---|
| J2 Toronto SaaS corp, 40 staff | `na` CA block: Business Number, beneficial owners (UBO); server API recommended | CA KYB via Persona, UBO capture, BN document label, integration ranking for SaaS |
| J3 US CBD seller, injected website | Injection flagged; T3; reviewer sees the injected text and its source | Reviewer console + evidence pack showing fenced untrusted text with its URL |
| J4 US tour operator | `refund_policy` required; T2 with reserve conditions | Refund-policy check executor; condition rendering in the merchant view |
| J5 UK pottery shop | Waitlist (unsupported region) | Mostly built; needs a Playwright journey and copy check |
| J9 Sanctions true positive | Auto-decline (strong match) with a human-reviewed appeal; no PII in logs | Appeal flow (merchant submits, analyst decides), decline template, SLA timer |
| All T3 cases | Analyst reviews and decides against the pinned bundle | Reviewer API, queue, approve/decline with reason codes, analyst SSO roles |

## Lanes and tasks (each ≤ 1 day; contracts first)

**C. Contracts (first, blocks the rest)**
1. OpenAPI: reviewer endpoints (`GET /v1/review/cases`, `GET /v1/review/cases/{id}` evidence pack,
   `POST .../decision`, `POST .../assign`), merchant appeal (`POST /v1/cases/{id}/appeal`), problem codes.
2. Events and DB: `case.appealed`, `review.decided`; tables for assignments and appeals (append-only, RLS by tenant).
3. Pack schema: refund-policy check, CA KYB provider, condition templates already in packs (verify).

**B. Backend (api + worker + policy)**
4. Reviewer module in `api`: queue with SLA age, filters (industry, region, age), assignment, tenant-scoped analyst
   roles from OIDC (ADR-0010).
5. Analyst decision: approve (T2 limits) or decline with reason code + note; evaluated against the **pinned** bundle
   (ADR-0001); four-eyes for declines (P1, flag).
6. Appeal flow: every decline (automated or analyst) opens one appeal; merchant adds details; a senior analyst who
   did not make the appealed decision decides; 5-business-day SLA.
7. Worker: resume the workflow after an analyst decision (approve → payment link; decline → declined).
8. CA KYB through Persona + UBO capture via vendor-hosted flow (no raw IDs in our systems); Middesk for US KYB
   when the segment requires it.
9. Refund-policy check executor (fetcher reads the merchant's site; pass/warn/fail) for J4.
10. Web-presence **category-match signal**, the planned second form of corroboration (ADR-0001 change log).

**A. Agents and evals (ADR-0015)**
11. `evals/` harness: golden set ≥ 100 synthetic merchants across all packs; red-team set ≥ 50 attacks (injection,
    cross-tenant, jailbreak, PII exfiltration); scorer and a CI job that fails on the gates.
12. Reviewer summary with citations (P1): every claim cites an evidence id; faithfulness scorer.
13. Injection handling for J3: signal shown to the analyst with source URL; never a decline on injection alone.

**F. Frontend (`apps/web`)**
14. Reviewer console: queue, case evidence pack (profile, checks, signals with sources, risk breakdown, policy
    version, audit trail, advisory summary), decision form. Accessible (WCAG 2.2 AA), analyst login.
15. Merchant views for review, conditions (reserve), decline + appeal, waitlist.

**Q. QA and security**
16. Playwright J2, J3, J4, J5, J9 page objects and journeys; authz matrix extended for analyst roles.
17. ZAP API scan over the new endpoints; k6 smoke still within SLO.
18. Threat model + security review of the reviewer surface; privacy review of the evidence pack (masked fields).

## Order and size
Contracts (1–3) → backend and agents in parallel (4–13) → frontend (14–15) → QA and review (16–18).
Rough size: 18 tasks, each ≤ 1 day, about 3–4× the M1 CI-fix round. Same verification bar as M1: everything runs
locally and in CI on synthetic data only.

## M2 contracts (tasks 1–3, drafted 2026-11-30; implement against these)

**OpenAPI** (`packages/contracts/openapi.yaml`, version 0.2.0, additive only). Staff auth is `staffBearer` with
tenant-scoped roles in the security array (`analyst`, `senior_analyst`; alternatives are ORed). The tenant comes
from the IdP org claim, mapped server-side. Every POST takes `Idempotency-Key` and every operation documents 429.

| Method + path | operationId | Roles | Notes |
|---|---|---|---|
| `GET /v1/review/cases` | `listReviewQueue` | analyst, senior_analyst | Filters `kind`, `industry`, `region`, `country`, `segment`, `assignee` (`me`/`unassigned`/`any`/sub; another analyst's sub needs senior), `sla_state`, `min_age_hours`, `max_age_hours`, `sort` (`due_at`/`opened_at`), `limit`, `cursor` → `ReviewQueuePage` |
| `GET /v1/review/cases/{case_id}` | `getReviewCase` | analyst, senior_analyst | `ReviewCaseEvidence`: case, review_item, profile, checks (vendor_ref, match_score, `category_match`), signals (`source_url` + `UntrustedExcerpt`), risk, pinned policy, decisions, `approval_options`, appeal, audit_trail, optional P1 `reviewer_summary` / `pending_proposal`. Every item has an `evidence_ref` |
| `POST /v1/review/cases/{case_id}/assign` | `assignReviewCase` | analyst (self), senior (others/takeover) | `{review_item_id, assignee, expected_assignee?}` → `ReviewAssignment` |
| `POST /v1/review/cases/{case_id}/unassign` | `unassignReviewCase` | assignee or senior | `{review_item_id, expected_assignee?}` |
| `POST /v1/review/cases/{case_id}/decision` | `decideReviewCase` | assignee | `ReviewDecisionRequest` oneOf `approve` (tier `T2_CONDITIONAL`, `reason_code`, `monthly_limit?` ≤ pinned T2, `additional_condition_codes?` ⊆ pinned tier2_conditions, `note?`) / `decline` (`reason_code`, `note`). 200 decided, 202 four-eyes proposal (P1) |
| `POST /v1/review/cases/{case_id}/decision/confirm` | `confirmReviewDecision` | senior ≠ proposer (P1) | `{proposal_id, confirm, note?}` |
| `POST /v1/review/cases/{case_id}/appeal/decision` | `decideAppeal` | senior_analyst, assignee | oneOf `uphold` / `overturn` (`appeal_id`, `reason_code`, `note`; overturn takes optional limit/conditions like approve) |
| `POST /v1/cases/{case_id}/appeal` | `submitAppeal` | merchant session (claimed) | `{statement}` → 202 `AppealAccepted` |

- `CaseView.appeal` (`AppealView`: status, outcome, due_at, statements_submitted/max, can_submit, template copy).
- SSE types: `appeal.opened`, `appeal.statement_received`, `appeal.decided`. Analyst decisions reuse `case.decided`.
- New ProblemCodes: `claim_required` (403), `review_item_not_open`, `review_assignment_conflict`,
  `pinned_bundle_unavailable`, `four_eyes_conflict`, `appeal_not_available`, `appeal_closed`,
  `appeal_statement_limit_reached` (409), `decision_outside_policy` (422).

**CloudEvents** (`packages/contracts/events/`, all `data` objects use `additionalProperties: false` and hold
ids/codes only; staff appear as `AnalystSubject`, which excludes `@`):
`com.onboardkit.review.queued.v1` (worker), `review.assigned.v1` (api; `action` assigned/unassigned),
`review.decided.v1` (api), `appeal.opened.v1` (worker), `case.appealed.v1` (api; merchant statement, no text),
`appeal.decided.v1` (api). Analyst decisions also emit the existing `case.decided.v1` with
`decided_by_kind: analyst`.

**DB** (`schema.sql` "M2 review and appeals" section = `0002_review_appeals`). All tables are RLS-forced with
`tenant_isolation`; all are append-only (trigger + SELECT/INSERT grant) except `review_queue` (SELECT/INSERT/UPDATE).
`decisions` gains `UNIQUE (tenant_id, id)` for composite FKs.
`policy_bundles` (pinned bundle canonical JSON; worker inserts at pin), `case_signals`, `appeals`,
`appeal_statements`, `review_queue` (+ indexes: one open item per case; `(tenant_id, due_at, id)`,
`(tenant_id, assignee_sub, due_at, id)`, `(tenant_id, industry_id, country, due_at)`, all `WHERE closed_at IS NULL`),
`review_assignments`, `review_summaries`, `analyst_decisions` (stages `final`/`proposed`/`confirmed`/`rejected`).
New id prefixes for `onboardkit_core.ids`: `rvw asg adc apl aps sig rsm`.

**Packs** (`policy.schema.json` + `packs/policy.yaml`, `packs/regions/na.yaml`; `onboardkit_policy.packs` models
mirror them; `decide()` is unchanged):
- `check_types.refund_policy`: `executor: web_policy_scan`, `provider: fetcher`, `terms`, `min_term_hits`,
  `candidate_paths`, `when_found: pass`, `when_missing: needs_document`, `when_unreachable: error`. A US tour
  operator (travel_ticketing 30 + segment ≥ 5) lands in T2 and gets the global `tier2_conditions`
  (`rolling_reserve` 10%/90 days, `payout_hold`) once the check passes (J4).
- `web_category_match`: `enabled: false`, `min_distinct_keyword_hits: 2`,
  `conflicting_industries: {food_beverage: [cbd_nutraceutical]}`. Executor contract for task 10: the worker sets
  `CheckResult.category_match` (`match|no_match|conflict|not_evaluated`) on `web_presence`, and decide() treats
  `match` as corroboration only when `enabled`. The same PR adds the loosening guardrail and the validator rule.
- `review`: `reason_codes.{approve,decline,appeal_uphold,appeal_overturn}`, `four_eyes_decline_segments: []`
  (P1), `max_appeal_statements: 3`.
- Templates: `decision.declined_after_review`, `appeal.received`, `appeal.upheld`, `appeal.overturned` (new
  outcome `appeal`).
- `na`: CA `kyb_provider: persona` (unchanged), CA `beneficial_owners` label now names UBO / ISC (25%+ votes or
  share value, or control in fact), `refund_policy` labels for US and CA. `business_number` already present.

**Sync latency budget (warm, p95 target < 500 ms; estimates to check with k6).** No LLM or vendor call on any of
these paths. The reviewer summary is written by the worker when the item opens.

| Step | `listReviewQueue` | `getReviewCase` | `decideReviewCase` / `decideAppeal` |
|---|---|---|---|
| Ingress + JWT (cached JWKS) + role/tenant | 12–35 ms | 12–35 ms | 12–35 ms |
| Idempotency row | n/a | n/a | 3–10 ms |
| Reads | 1 indexed query, 5–15 ms | ~8 queries (audit capped at 100), 15–40 ms | case + item `FOR UPDATE`, 3–10 ms |
| Pinned bundle (LRU by hash, else `policy_bundles`) + validate | n/a | 0–10 ms (approval options) | 0–10 ms + < 2 ms |
| Writes (decision, analyst_decision, queue, audit, events) + DBOS `send` + commit/publish | n/a | audit `review.viewed` 5–10 ms | 20–45 ms |
| **Expected p95** | **~20–50 ms** | **~35–95 ms** | **~40–110 ms** |

## Not in M2
Policy studio and simulator (J6), activation agent (J7), funnel and experiments, tenant admin portal (M3);
DSAR, retention, ADMT notices (M4, ADR-0014); KMS adapter and hosted deploy (decisions D9, D13).
