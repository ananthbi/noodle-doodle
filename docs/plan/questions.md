# Phase 1: questions, decisions and open items

| | |
|---|---|
| Owner | Claude Code (lead engineer) |
| Approver | Balaji |
| Last updated | 2026-11-26 |
| Status | Batch 1 ADR review in progress (0001–0003) |

All prices and timings below are **estimates to verify at setup** and to validate with a spike in M0.

---

## 1. Decisions recorded (Balaji, 2026-11-26)

| # | Decision | Lands in |
|---|---|---|
| D1 | **Infra budget: $20/month total across all environments**; free tiers wherever possible | PRD §8, ADR-0007 (and 0003, 0005, 0006, 0012) |
| D2 | **Public** GitHub repository | ADR-0013 |
| D3 | **Multi-tenant by default**, plus a **tenant admin portal** with a default configuration for new tenants | PRD §5.10, ADR-0016 (new), 0002, 0003, 0006, 0010, 0014 |
| D4 | **Git is the source of truth** for packs, policy and tenant policy overlays | ADR-0002, 0013 |
| D5 | No country packs. One **`na` region** whose countries are **US** and **CA** | ADR-0002 |
| D6 | Auto-decline protocol accepted: only a **strong** sanctions match (above a pack-configured threshold) or a **prohibited industry** (merchant-confirmed) auto-declines, and both get a human-reviewed appeal. A potential match blocks activation and goes to T3 | ADR-0001 |
| D7 | **Launch regions: US and Canada only** | PRD §6/§7/§14, ADR-0002, 0014 |
| D8 | Synthetic data and vendor test identities only. All non-blocking defaults in §5 accepted | This file |
| D9 | **Order of work: M2 risk journeys first, then a hosted Fly sandbox** (2026-11-29) | ADR-0007, docs/plan/sandbox-deploy-checklist.md |
| D10 | ADRs 0001–0003 extended to M2 unchanged except: corroboration for AI-classified industries near a restricted one (`food_beverage` today), and one vault key per caller (2026-11-29) | ADR-0001, 0002, 0003; threat model T-L3, T-V1 |
| D11 | Threat-model Q2 (per-caller vault keys) and Q5 (webhook rate limit, 120/min per IP): yes, built 2026-11-29 | docs/security/threat-model.md |
| D12 | ADR-0015 accepted for M2 as written; ADRs 0004–0013 and 0016 extended to M2 unchanged (2026-11-29) | docs/adr/README.md |
| D13 | Threat-model Q3: **KMS adapter before any hosted sandbox holds vendor test data**; a throwaway mock-only demo may skip it (2026-11-29) | ADR-0006, infra/README.md, docs/plan/sandbox-deploy-checklist.md |

---

## 2. Open questions

### Blocking

| # | Question | Why it matters | Default (used unless you object) | Affects |
|---|---|---|---|---|
| Q1 | **Which milestone must be demo-ready, and by when?** (See §4 for what each milestone delivers.) | Sets the backlog's critical path and how lanes get staffed | M1 (J1 end to end) as the first demo target | PRD §11, Phase 2 backlog |
| Q2 | **Where tenant config lives.** Policy-affecting tenant config (overlays) in Git under `tenants/<id>/`; operational settings (users, branding, contacts, notification prefs) in the DB, edited in the portal | D4 says Git is the source of truth; the repo is public, so tenant overlays are public. That's fine with synthetic tenants | As stated | ADR-0002, 0016 |
| Q3 | **Tenant policy guardrails.** Tenants may **tighten** policy freely; **loosening** past platform guardrails (auto-approve ceiling, un-restricting an industry, removing a base check) needs a platform approver | Keeps "zero false auto-approvals" (G3) a platform guarantee rather than a per-tenant one | As stated | ADR-0002, 0016 |
| Q4 | **Isolation model.** One pooled database with `tenant_id` on every table plus Postgres RLS; vault key hierarchy KEK → per-tenant key → per-subject data keys | Cheapest model that still isolates. Offboarding a tenant becomes a crypto-shred | As stated | ADR-0006, 0016 |
| Q5 | **Privacy roles.** The tenant is the **controller** for its merchants' data; the OnboardKit operator is the **processor** (DPA template per tenant) | Drives notices, DSAR routing and the RoPA layout | As stated | ADR-0014 |
| Q6 | **The `na` pack keeps a small per-country block** for what can't be shared: currency (USD/CAD), limits in minor units, document labels (SSN/EIN vs SIN/BN), KYB vendor (Middesk US, Persona CA). This doesn't reintroduce country packs | A single region with two currencies and two ID systems can't work without it | As stated | ADR-0002 |
| Q7 | **Journey rewrites for US/CA:** J2 Toronto SaaS corporation (BN + UBO); J3 US CBD seller whose site has a prompt injection; J4 US tour operator (T2 + reserve); J5 UK merchant → waitlist; J6 the studio adds **UK** as a sandbox demo region (UK isn't launched) → the J5 merchant onboards | J2–J5 were EU/UK merchants, now outside launch regions | As stated (applied to PRD §6, marked revisable) | PRD §6, evals, E2E |

### Non-blocking (defaults accepted per D8)

| # | Topic | Default |
|---|---|---|
| N1 | PRD §8 cost row | Updated to $20/month total (D1) |
| N2 | Merchant identity | An anonymous chat session, claimed by email magic link before the first PII field is collected (ADR-0010, FR-1.6) |
| N3 | EU vault / residency | Design-only in v1; P2 (ADR-0006/0014) |
| N4 | Anthropic zero data retention | Needs a sales agreement; synthetic data only until it's signed (ADR-0008) |
| N5 | Vendor accounts | Persona, OpenSanctions, PayPal Developer, Anthropic, Resend this week; Middesk via sales; Persona KYB first (ADR-0008) |
| N6 | Notice/DPIA reviewer | Flag for a privacy advisor before any live data; not needed for the synthetic demo (ADR-0014) |
| N7 | fr-CA copy for Quebec merchants (Charter of the French language) | en-US/en-CA at launch; fr-CA as P1; flagged for legal review before live data |
| N8 | Prototype `uk`/`eu` packs | Left out of the v1 launch bundle; kept as policy-studio demo proposals |

---

## 3. NFR answers (from Balaji's questions)

### 3.1 What it costs to meet RPO ≤ 5 min / RTO ≤ 1 h
State that must survive: core Postgres, vault Postgres, and the vault KEK. Redis can be rebuilt; object storage
(R2) is durable.

| Option | How | RPO / RTO | Covers | Extra $/mo |
|---|---|---|---|---|
| **R0 (recommended)** | Managed Postgres free tier with built-in PITR (Neon), plus a nightly logical dump to R2 (a different provider) via GitHub Actions cron, plus a quarterly restore drill in CI | **Seconds–minutes / ~30 min** for bad migrations, deleted data, compute crashes. **24 h / ~1 h** if the DB provider is lost | All but a provider-wide outage | **$0** |
| R1 | Self-managed Postgres on Fly volumes with WAL-G continuous archiving to R2 (`archive_timeout` 60 s) and a scripted restore | **≤ 1–5 min / ≤ 1 h** even if the DB provider is lost | All but a simultaneous Fly + Cloudflare loss | ~$6–8, and we run Postgres ourselves |
| R2 | Managed HA: Multi-AZ primary + cross-region replica (e.g. RDS) | ~0 / minutes | Regional outages too | ~$50–100+ (over budget) |

Recommendation: **R0**, with the provider-outage gap documented and R1 as the upgrade path (+~$7, still under
$20). Decided in ADR-0006/0007.

### 3.2 Expected response times with cold starts
Everything co-located in one region (e.g. Fly `iad`, Neon `us-east-1`, Upstash `us-east-1`).

| Path | All scale-to-zero ($0) | api + vault kept warm (~$5/mo, recommended) |
|---|---|---|
| Sync API, warm (the SLO) | p95 ~50–150 ms; target < 500 ms holds | same |
| First request after idle | ~1.5–3.5 s (machine start ~0.3–1 s + Python import ~0.5–1.5 s + Neon wake ~0.3–1 s) | **~0.5–1.5 s** (only Neon wake) |
| Agent turn ack | < 300 ms warm; ~1.5–3.5 s cold | < 300 ms; ~0.5–1.5 s cold |
| First streamed LLM token | p95 ~1.5 s warm; ~3–5 s cold | ~2–3 s cold (worker still scales to zero) |

Proposed SLO wording (ADR-0011): the **< 500 ms SLO covers the warm path**; **cold-start latency is a separate SLI
(target p95 ≤ 3 s)**, reported on its own; a "demo mode" warmer runs before scheduled demos. The worker scales to
zero so Neon can suspend and stay within free compute hours; the api or a scheduled cron wakes it, so 24 h/7 d
nudges fire within about 15 minutes of their due time.

### 3.3 The $20/month budget
| Item | Approach | $/mo |
|---|---|---|
| LLM (Claude API) | Console spend cap; small model for intake; prompt caching; offline provider in CI; real-model evals on demand | 6–8 |
| Compute: api + vault always-on (smallest machines) | Fly.io or Cloud Run min-instances (ADR-0007) | ~5 |
| Compute: worker + fetcher | Scale-to-zero, woken on demand or by cron | 0–2 |
| KEK | One managed KMS key; per-tenant and per-subject keys wrapped under it | 0–1 |
| Domain | One demo domain | ~1 |
| Postgres ×2 (core, vault) | Neon free, two projects | 0 |
| Redis / object store / WAF / CDN | Upstash free; Cloudflare R2 + free WAF/DDoS | 0 |
| Web, IdP, observability, errors, email | Vercel Hobby or Cloudflare Pages; Auth0 or Clerk free (organizations = tenants); Grafana Cloud free; Sentry free; Resend free | 0 |
| Durable workflows | Postgres-backed library in the worker (ADR-0005) | 0 |
| Vendors | Persona, PayPal, Middesk sandboxes; OpenSanctions trial credits + mock | 0 |
| Sandbox environment | Ephemeral Docker Compose on GitHub Actions runners (free for public repos) | 0 |
| **Total** | Leaves $3–6 of headroom | **~$13–17** |

**What $20 can't buy (documented as gaps with upgrade paths, ADR-0007):** 99.9% availability (free tiers have no
SLA), separate cloud *accounts* (we use separate projects/orgs instead), a load test against cloud infrastructure at
1,000 sessions (run in ephemeral CI instead), service-mesh mTLS (encrypted private network + app-level mTLS at the
vault boundary instead), and cross-region DR.

---

## 4. Milestone outcomes (for Q1)

| Milestone | What you'll be able to see and do | Why it matters | Exit evidence |
|---|---|---|---|
| **M0 Foundations** | A public repo whose pipeline deploys empty `web`/`api`/`worker`/`vault`/`fetcher` services to free-tier prod; contracts merged (OpenAPI, DB schema with `tenant_id` + RLS, events, pack JSON Schema); a cost dashboard under $20 | Engineering credibility: spec-first, gates, supply chain. Tenancy is in from day one | Green pipeline; signed images; empty services live |
| **M1 Happy path** | **J1**: a US sole-prop candle maker chats → T1 → PayPal sandbox payment in ≤ 5 min on the default tenant. Persona + OpenSanctions + PayPal, policy engine, vault, audit chain | The core demo: signup to first payment in minutes; the model proposes, the policy decides | J1 E2E green; p95 < 500 ms at 100 sessions in CI |
| **M2 Risk paths** | J2–J5 and J9 (US/CA versions): Canadian SaaS corp, injected CBD site → review, US tour operator → T2, UK merchant → waitlist, sanctions hit → decline + appeal. Reviewer copilot | The trust story: injection defense, humans own adverse outcomes, 0 false auto-approvals gated in CI | Evals green; ZAP baseline clean |
| **M3 Platform** | **J6** studio: propose → simulate → second approver → bot PR → CI → live in < 1 day. **J7** activation agent with holdout. Funnel and experiments. **Tenant admin portal**: create a second tenant from defaults and tighten its policy | Onboarding as a platform: config, not code, across tenants | J6, J7 and the tenant-isolation suite green |
| **M4 Trust & scale** | **J8** DSAR crypto-shred, retention, ADMT + Quebec Law 25 notices, 1,000-session k6 in ephemeral CI, DR restore drill, prod hardening | Compliance-ready, with scale evidence | k6 SLOs met in CI; restore ≤ 1 h; privacy review |

M0 → M1 is the critical path to the first demo (about 40% of total effort). M2 is what makes it credible to a
payments audience.

---

## 5. Findings from the reference prototype (inputs to the ADRs)
- `policy.py:decide()` auto-declines on **any** failed check. That contradicts ADR-0001: only legal prohibitions
  may auto-decline. Fixed in the ADR as "non-legal failure → T3".
- `decide_after_review()` re-composes the policy from the **live** registry instead of the case's pinned version,
  which breaks FR-3.5 replay. ADR-0002 adds per-case version pinning.
- `packs._deep_merge` replaces lists wholesale, so an override can silently drop a required check. ADR-0002 adds
  explicit list operators.
- The copilot suggests "Decline" whenever it detects injection, but a third party can plant that text. ADR-0001 now
  forbids decline suggestions based on injection alone.
- Post-review conditions (reserve, payout hold) are hard-coded. ADR-0002 moves them into packs.
- Limits are in major units and the single `currency` field is per region. ADR-0002 moves to integer minor units
  with a per-country currency.
- The demo ran cleanly: J1 → T1 (risk 20); Hempwell CBD + injection → T3 (risk 152); audit chain verified (14 entries).
