# PRD: OnboardKit, an agentic merchant onboarding platform

| | |
|---|---|
| Owner | Balaji Ananthanpillai (Product) |
| Status | Draft v1.1 (Phase 1 decisions applied) |
| Last updated | 2026-11-26 |
| Companion docs | `docs/engineering-standards.md`, `docs/adr/`, `docs/industry-analysis.md`, `docs/plan/questions.md`, `reference-prototype/` |

**Change log v1.1 (2026-11-26, Balaji's decisions D1–D8 in `docs/plan/questions.md`)**
- §4: added the platform admin and tenant admin personas (D3).
- §5.10: new **Tenant administration** capability, FR-10.1–10.5 (D3).
- §6: journeys J2–J6 rewritten for US/Canada launch regions (D7; Q7, revisable).
- §7: KYB international row now covers Canada (D7).
- §8: cost row set to **$20/month total across all environments** (D1); the cold-start SLI note was added.
- §11: tenant admin portal added to M3; tenant data model added to M0 contracts.
- §14: items 1, 3 and 5 answered.

> **For Claude Code:** this PRD sets *what* and *why*. `docs/engineering-standards.md` sets non-negotiable *how*.
> Architecture choices are open until the matching ADR in `docs/adr/` is **Accepted** by Balaji. Do not write
> implementation code that depends on an ADR still marked Proposed.

---

## 1. Summary

OnboardKit is a reusable, policy-driven platform that takes **any merchant, in any industry, in any supported region**
from "I want to accept payments" to **first transaction received**, in one guided conversation. It combines:

1. A **merchant-facing onboarding agent** that drafts the application from what the merchant says and their public web
   presence, asks only for what's missing, and sets up the fastest integration path.
2. **Real verification vendors** (KYC, KYB, sanctions/PEP) orchestrated by a durable workflow.
3. A **deterministic policy engine** composed from *region × industry × segment* packs. **The model proposes; the
   policy decides.** The LLM can never approve, decline or change risk.
4. A **reviewer copilot** that gives human analysts an evidence pack for borderline cases. Humans make every adverse
   decision.
5. A **policy studio** where Risk/Product change rules as versioned config, **simulate impact** (activation, review
   load, expected loss) on historical applicants, and ship with four-eyes approval.
6. An **activation agent** that re-engages stalled merchants, with a holdout so its lift is measurable.

North-star metric: **time from signup to first transaction (TTFT)**, not "approved".

## 2. Problem

- Onboarding friction loses merchants before they earn anything. Industry data: incumbent banks spend about $496 to onboard a
  merchant vs. $214 at PayTechs (Capgemini World Payments Report 2026), and 70% of financial institutions lost clients
  to slow onboarding (Fenergo 2025). See `docs/industry-analysis.md`.
- Friction mostly comes from *how* checks are sequenced and presented, not from the regulations themselves: long upfront
  forms, repeated document requests, no status visibility, one-size-fits-all underwriting.
- Platform teams hard-code onboarding per market and vertical. Launching a new region or industry is an engineering
  project, so compliance changes are slow and rarely measured before they ship.
- AI tooling is arriving, but usually in one of two shapes: (a) back-office compliance agents for analysts, or
  (b) form-based hosted onboarding. Few systems join the merchant experience, policy-as-config and human oversight in
  one auditable platform.

## 3. Goals and non-goals

**Goals (v1)**
- G1. A low-risk sole proprietor reaches a sandbox first transaction in **≤ 5 minutes median**.
- G2. A new region or industry launches via **config only** (pack + optional executor), with a simulation report.
- G3. **Zero** auto-approvals of merchants the policy marks restricted or forces to review (enforced by evals in CI).
- G4. Every decision is reproducible from (inputs, policy version) and recorded in a tamper-evident audit log.
- G5. Meet the NFRs in §8: p95 < 500 ms for synchronous APIs, 1,000+ concurrent sessions, 10K merchants.
- G6. Privacy by design for GDPR and CCPA/CPRA, including CCPA ADMT obligations (compliance date 2027-01-01).

**Non-goals (v1)**
- Moving real money or holding funds. Payments run against the **PayPal sandbox** only.
- Card data. The platform stays **out of PCI DSS scope**: no PAN ever touches our systems.
- Ongoing transaction monitoring or periodic re-KYC (designed for, not built; see §11).
- Native mobile apps (responsive web only).
- Underwriting credit products.

## 4. Users and jobs to be done

| Persona | Job to be done | Primary surface |
|---|---|---|
| **Merchant** (sole prop, SMB, enterprise; any vertical) | "Get me able to take payments quickly without making me fill in what you could look up." | Onboarding agent (web) |
| **Risk/compliance analyst** | "Decide quickly and defensibly on the cases automation shouldn't decide." | Reviewer copilot |
| **Risk/Product policy owner** | "Change onboarding rules for a market or vertical and know the impact before it ships." | Policy studio |
| **Growth PM / ops** | "See where merchants drop off and run experiments to fix it." | Funnel and experiment dashboard |
| **Platform engineer** | "Add a market, vendor or check without a rewrite." | Packs, provider interfaces, APIs |
| **Auditor / regulator** | "Show me why this merchant was approved, by whom, under which rules." | Audit log, evidence export |
| **Platform admin** (operator) | "Stand up a new tenant in minutes with safe defaults, and keep tenants isolated." | Tenant admin portal |
| **Tenant admin** (a platform or business unit using OnboardKit) | "Run onboarding for my merchants with my users, branding and a stricter policy where I need it." | Tenant admin portal, policy studio |

## 5. Scope: capabilities and functional requirements

Priority: **P0** = MVP must-have, **P1** = v1, **P2** = later. Claude Code decomposes these into tasks (see CLAUDE.md).

### 5.1 Merchant onboarding agent (P0)
- FR-1.1 Merchant starts with free text and an optional URL or social handle. Agent drafts a structured profile:
  business name, industry, segment, region, sales channels, expected volume.
- FR-1.2 Public web content is fetched by a sandboxed fetcher, treated as **untrusted**, scanned for prompt injection,
  and passed to the model only inside delimiters. Injection attempts become a risk signal that forces review.
- FR-1.3 Merchant confirms or corrects the draft in natural language or with structured edits. Explicit merchant edits
  override model inference.
- FR-1.4 **Progressive disclosure:** ask only for what the composed policy requires, when it's required.
- FR-1.5 Sensitive fields (SSN/EIN/national IDs, ID documents) are collected by **vendor-hosted components** (e.g. the
  Persona inquiry flow) or our vault-backed inputs. They are tokenized on receipt and never stored or logged raw
  outside the vault.
- FR-1.6 Real-time status: the UI streams agent messages and check progress (SSE). Every state survives refresh and
  device change (resume link).
- FR-1.7 Merchant-facing copy for decisions comes from **approved templates**. The LLM may choose the template and fill
  variables but never free-writes a decision.
- FR-1.8 Accessibility: WCAG 2.2 AA. i18n-ready strings (en-US at launch; de-DE and en-GB as P1).

### 5.2 Verification orchestration (P0)
- FR-2.1 Required checks = `region.base_checks ∪ region.segment_checks[segment] ∪ industry.extra_checks`.
- FR-2.2 Built-in executors (vendor-backed): `identity` (KYC: document + selfie), `business_registration` (KYB),
  `tax_id` (TIN match where supported), `beneficial_owners` (UBO KYC), `sanctions_pep` (people and entities),
  `web_presence`. Any other check named in a pack defaults to a document-collection check.
- FR-2.3 Vendor calls are **asynchronous** and durable: retries with backoff, idempotency keys, timeouts, webhook
  completion and dead-letter handling. A slow vendor never blocks an API request.
- FR-2.4 Provider interfaces make vendors swappable per region (e.g. Middesk for US KYB, Persona KYB for international).
- FR-2.5 Vendor sandbox only in local and sandbox environments. Prod uses vendor sandbox/test mode until the go-live gate
  in §10 is passed.

### 5.3 Policy engine and packs (P0)
- FR-3.1 Packs (YAML, JSON-Schema validated, versioned): region, industry, segment, integration catalog, global policy
  (thresholds, signal weights, forced-review signals, tier conditions).
- FR-3.2 Deterministic evaluation → `Decision{tier, risk_score, reasons[], limits, conditions, policy_version}`.
  Tiers: T1 auto-approve, T2 approve with conditions, T3 human review, Decline.
- FR-3.3 **Adverse decisions are human-only** (§9.3) except hard legal prohibitions (confirmed sanctions match,
  prohibited industry in region), which still get a human-reviewed appeal path.
- FR-3.4 An unknown industry falls back to a conservative `_unknown` pack. Unsupported regions → waitlist.
- FR-3.5 Every decision stores the exact policy version and its inputs. Replaying it reproduces the same decision.

### 5.4 Reviewer copilot (P0)
- FR-4.1 Queue of T3 cases with SLA timers, filters (region, industry, age) and assignment.
- FR-4.2 Evidence pack: profile, checks with vendor references, signals with sources, risk breakdown, policy version,
  masked documents, audit trail and an LLM-written **summary with citations to the evidence** (P1). The suggestion is
  labeled advisory.
- FR-4.3 Approve (T2 limits) or decline with a reason code and note. Analyst identity comes from SSO. Four-eyes for
  declines of enterprise merchants (P1).
- FR-4.4 Analyst outcomes feed the eval set: disagreements with the suggestion are logged for review (P1).

### 5.5 Integrate and first transaction (P0)
- FR-5.1 Rank integration options by channel fit, segment fit and industry preference.
- FR-5.2 Create a test payment artifact in the PayPal sandbox (Orders v2) and complete it via a sandbox buyer.
  Completion arrives by **verified webhook**.
- FR-5.3 TTFT is recorded per merchant.

### 5.6 Activation agent (P1)
- FR-6.1 Triggers: stalled in confirm/verify ≥ 24h; approved with no transaction after 7 days.
- FR-6.2 Deterministic holdout (default 20%), frequency caps, quiet hours, and opt-out honored. Email via a
  transactional provider in sandbox mode.
- FR-6.3 Lift reported against holdout in the dashboard.

### 5.7 Policy studio (P1; simulation itself is P0)
- FR-7.1 Author a proposal as a pack override (YAML), with schema validation and a diff view.
- FR-7.2 Simulate on a population (synthetic in v1; replay of historical applicants once data exists). Output:
  auto-approve rate, expected activations, review queue/day, analyst FTE, expected loss, and per-region breakdown.
- FR-7.3 Four-eyes approval (approver ≠ author), versioned rollout behind a feature flag, and one-click rollback.
- FR-7.4 Natural-language drafting of overrides (P2). The output is always a reviewable diff, never auto-applied.

### 5.8 Analytics and experimentation (P1)
- FR-8.1 Standard funnel: started → profile confirmed → checks complete → approved → first transaction, sliceable by
  region, industry, segment and channel.
- FR-8.2 Experiment assignment service (deterministic hashing), exposure logging, and guardrail metrics (false-approve
  rate, review SLA). First experiment: conversational vs. form onboarding.
- FR-8.3 Events conform to a versioned event schema (CloudEvents envelope).

### 5.9 Privacy and trust features (P0)
- FR-9.1 Notice at collection, including the ADMT pre-use notice, shown before any data is collected.
- FR-9.2 DSAR APIs: access/export, correction, deletion (with legal-hold exceptions for AML retention), plus
  "opt out of automated decision" → route to human review.
- FR-9.3 Consent and preference records for marketing nudges (separate from the legal basis for KYC).
- FR-9.4 Data retention scheduler with crypto-shredding of vault keys at end of retention.

### 5.10 Tenant administration (data model P0; portal P1)
OnboardKit is **multi-tenant by default** (ADR-0016). A tenant is a platform or business unit that onboards its own
merchants.
- FR-10.1 A platform admin can create, suspend and offboard tenants in the admin portal (P1).
- FR-10.2 A new tenant inherits the **default configuration**: the `na` region (US, CA), the default pack bundle,
  platform thresholds, the decision template set, the default role set and notification defaults. Its policy
  overlay starts empty (P0 data model, P1 portal).
- FR-10.3 Tenant admins manage their users and roles and their branding, and propose policy overlays through the
  Git-backed policy-studio flow. Overlays may tighten policy freely; loosening past platform guardrails needs a
  platform approver (P1).
- FR-10.4 Offboarding a tenant crypto-shreds its vault key hierarchy, except data under legal hold (P1).
- FR-10.5 Tenant isolation is enforced in the database (RLS) and tested on every endpoint, role and cross-tenant
  object (P0, hard CI gate).

## 6. Key user journeys (acceptance scenarios)

These become Playwright E2E tests and eval cases. Sample merchants are fixtures in `reference-prototype/fixtures`.

| # | Journey | Expected outcome |
|---|---|---|
| J1 | US sole-prop candle maker, Instagram + markets | T1; payment link + QR recommended; sandbox payment; TTFT ≤ 5 min |
| J2 | Toronto SaaS corporation, 40 employees | `na` pack, CA block: CRA Business Number, individuals with significant control (UBO); server API recommended |
| J3 | US CBD seller whose website contains a prompt injection | Injection flagged; T3; reviewer sees the injected text and its source |
| J4 | US tour operator (higher-risk vertical) | refund_policy required; T2 with reserve conditions |
| J5 | UK pottery shop (UK isn't a launch region) | Waitlist (unsupported region) |
| J6 | Policy studio: add UK (sandbox demo) → simulate → second person approves → bot PR → CI → J5 merchant onboards | New pack live; audit entry; simulation report stored |

*J2–J6 rewritten 2026-11-26 for the US/Canada launch (D7); revisable per Q7 in `docs/plan/questions.md`.*
| J7 | Merchant abandons at the ID step | Resume nudge after 24h (nudge arm); holdout recorded |
| J8 | Merchant submits a DSAR deletion | PII crypto-shredded except data under legal hold; confirmation issued |
| J9 | Sanctions true positive (vendor test value) | Decline with human-reviewed appeal path; no PII in logs |

## 7. Vendors and providers (real, sandbox-first)

| Capability | Primary | Alternate | Access notes (verify at setup) |
|---|---|---|---|
| KYC (ID doc + selfie) | **Persona** | Plaid Identity Verification | Persona sandbox key on sign-up. Plaid IDV sandbox needs an access request. |
| KYB (US registration, TIN) | **Middesk** | Persona KYB | Middesk keys come with an account (sales-led). Sandbox uses trigger values. |
| KYB (Canada; other countries later) | **Persona KYB** | Middesk (US only) | Selected per country in the `na` pack |
| Sanctions/PEP | **OpenSanctions API** (`/match`) | Persona watchlist reports | Trial credits with a business email, then per-query pricing. Self-hosted `yente` is an option. |
| Payments | **PayPal sandbox** (Orders v2, webhooks) | Stripe test mode | Free sandbox app |
| LLM | **Claude** (Anthropic API), tool use + structured outputs | Offline heuristic provider for CI | Zero-retention terms; only tokenized data sent |
| Email | Postmark or Resend (sandbox) | SES | Transactional only |
| Web fetch | Our own sandboxed fetcher (allowlisted egress, size/time limits) | | Never from the agent process directly |

Vendor choice per capability is finalized in **ADR-0008**. If a vendor's sandbox access is not granted within the
first sprint, the provider interface ships with a contract-tested mock and the real adapter follows.

## 8. Non-functional requirements

| Area | Requirement |
|---|---|
| Latency | p95 **< 500 ms**, p99 < 1 s for all synchronous API endpoints at target load. Agent turns: request acknowledged < 300 ms; first streamed token p95 < 1.5 s (LLM-bound, measured separately). Vendor checks are async. |
| Concurrency | **1,000+** concurrent merchant sessions (SSE connections + 1 agent turn / 20 s / session) without SLO breach. |
| Volume | **10,000** merchants onboarded in a 30-day window; 50K cases in DB with no query > 100 ms p95. |
| Availability | 99.9% monthly for merchant and reviewer APIs in prod; RPO ≤ 5 min, RTO ≤ 1 h. |
| Durability | No lost onboarding state across deploys or worker crashes (durable workflows). |
| Security | OWASP Top 10:2025, OWASP API Security Top 10 (2023), OWASP Top 10 for LLM Applications and Agentic Applications, ASVS Level 2 target. Details in standards doc. |
| Privacy | GDPR, UK GDPR, CCPA/CPRA incl. ADMT and risk-assessment regulations. Data minimization, purpose limitation, residency option for EU. |
| Accessibility | WCAG 2.2 AA |
| Observability | OpenTelemetry traces/metrics/logs end to end, including per-agent-step spans and LLM token/cost metrics. |
| Cost | **≤ $20/month total across all environments**, using free tiers wherever possible (D1, ADR-0007). Gaps this budget creates (no SLA, cold starts, no service mesh, CI-only load tests) are documented in ADR-0007 with upgrade paths. |
| Cold start | Scale-to-zero is allowed. The latency SLOs above apply to the warm path; first-request-after-idle latency is a separate SLI, target p95 ≤ 3 s (ADR-0011). |

## 9. Trust model (product-level rules)

1. **The model proposes; the policy decides.** LLM output feeds profile fields only. Decisions come from the policy
   engine or a human.
2. **Untrusted content is data.** Website/social/document text never becomes instructions or a decision input
   except through typed extraction.
3. **Automation may approve; only humans decline,** except hard legal prohibitions, which still get a human appeal.
   This supports GDPR Art. 22 and the CCPA ADMT rights to human review and appeal.
4. **Least data:** the LLM sees tokens, never raw identifiers. Analysts see masked values unless a purpose-bound
   reveal is logged.
5. **Everything is explainable:** reasons, policy version and evidence sources are shown to analysts, and an
   appropriately simplified version to merchants.

## 10. Environments and release

| Env | Purpose | Data | Vendors | Deploy |
|---|---|---|---|---|
| **local (dev)** | Developer machine, Docker Compose | Synthetic only | Mocks + vendor sandboxes (opt-in) | Manual |
| **sandbox** | Integration, demos, load/security tests | Synthetic + vendor test identities | Vendor sandboxes | Auto on merge to `main` |
| **prod** | Public demo with production-grade infra and controls | Allowlisted demo users; vendor **sandbox/test mode** until go-live gate | Sandbox → live only after gate | Tagged release + manual approval |

**Go-live gate for live vendor keys** (out of scope for v1, documented): legal entity and vendor contracts, DPAs
signed, DPIA and CCPA risk assessment complete, privacy notice published, pen test passed, incident response tested.

## 11. Milestones (proposed; Claude Code refines in the backlog)

| Milestone | Content | Exit criteria |
|---|---|---|
| **M0 Foundations** | ADRs accepted, repo scaffold, CI/CD skeleton, IaC for prod (free tier) + ephemeral sandbox, contracts (OpenAPI, DB schema incl. `tenant_id` + RLS, event schema) | Empty services deploy to sandbox through the full pipeline |
| **M1 Happy path** | J1 end to end with Persona + OpenSanctions + PayPal sandbox, policy engine, vault, audit | J1 E2E green in CI; p95 < 500 ms at 100 sessions |
| **M2 Risk paths** | J2–J5, J9: reviewer copilot, injection defense, multi-region packs, Middesk | Evals: 0 false auto-approvals; OWASP ZAP baseline clean |
| **M3 Platform** | Policy studio + simulator + four-eyes (J6), activation agent (J7), funnel + experiments, tenant admin portal (FR-10.x) | J6, J7 and tenant-isolation suite green; simulation report stored with version |
| **M4 Trust and scale** | DSAR (J8), retention, ADMT notices, load test at 1,000 sessions / 10K merchants, prod deploy | k6 SLOs pass; privacy review signed off; prod live |

## 12. Success metrics

| Metric | Target (sandbox demo) |
|---|---|
| Median TTFT, T1 merchants | ≤ 5 min |
| Auto-decision rate (T1+T2 of decided) | ≥ 70% on the synthetic mix |
| False auto-approve on the restricted/forced-review eval set | **0** (hard CI gate) |
| Industry classification accuracy (golden set) | ≥ 90% |
| Reviewer time to decision with copilot | < 3 min median (usability test) |
| Policy change lead time (proposal → live with simulation) | < 1 day |
| API p95 at 1,000 concurrent sessions | < 500 ms |

## 13. Risks

| Risk | Mitigation |
|---|---|
| Vendor sandbox access delayed (sales-gated) | Contract-tested mocks behind provider interfaces; Persona and OpenSanctions as self-serve first |
| LLM latency vs. 500 ms SLO | SLO applies to sync APIs; agent turns stream; async vendor calls; offline fallback |
| Prompt injection / agent misuse | Typed extraction, no decision tools for the model, injection signal → review, egress allowlist, evals |
| Over-engineered microservices for this scale | ADR-0003 caps deployables; split only with evidence |
| Real PII in a portfolio project | Synthetic/test identities only until the go-live gate; allowlisted prod users |
| Cost overrun | Budgets/alerts per env; scale-to-zero where possible; LLM token budgets per session |

## 14. Open decisions for Balaji (resolved through ADR review)

1. Cloud and budget: **answered**, $20/month total, free tiers wherever possible (D1). → ADR-0007 (now free-tier PaaS)
2. Backend language: Python/FastAPI (agent ecosystem) vs. TypeScript end to end. → ADR-0004
3. Durable workflows: Temporal Cloud vs. Postgres-backed jobs. → ADR-0005 (budget now points to Postgres-backed DBOS)
4. Vendor accounts: which you can sign up for this week (Persona, OpenSanctions, PayPal dev, Anthropic; Middesk via sales). → ADR-0008
5. EU data residency in v1 or design-only: **answered**, design-only (launch regions are US and Canada). → ADR-0006 / ADR-0014
6. Timeline: which milestone must be demo-ready, and by when.
