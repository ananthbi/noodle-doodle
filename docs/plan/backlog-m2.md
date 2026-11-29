# M2 backlog: risk paths (draft for Balaji's approval)

Status: draft, 2026-11-29. Gate: ADRs 0001–0013, 0015 and 0016 are accepted for M2 (docs/adr/README.md). ADR-0014
(privacy, M4) stays Proposed, so nothing here builds DSAR, retention jobs or ADMT notices.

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
6. Appeal flow: automated declines open an appeal; merchant adds details; analyst decides; 5-business-day SLA.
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

## Not in M2
Policy studio and simulator (J6), activation agent (J7), funnel and experiments, tenant admin portal (M3);
DSAR, retention, ADMT notices (M4, ADR-0014); KMS adapter and hosted deploy (decisions D9, D13).
