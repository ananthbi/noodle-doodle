# ADR-0016: Multi-tenancy model

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26
- **Deciders:** Balaji (product owner); Claude Code (author)
- **Related:** PRD §5.10 (FR-10.1–10.5); ADR-0002, ADR-0003, ADR-0006, ADR-0010, ADR-0012, ADR-0014; decisions D1, D3, D4

## Context
Balaji decided OnboardKit is **multi-tenant by default**, with a **tenant admin portal** and a **default
configuration** for new tenants (D3). A tenant is a platform or business unit that onboards its own merchants under
its own policy overlay, users and branding. Constraints: $20/month (D1); Git as the source of truth for policy (D4);
no raw PII outside the vault; tenant offboarding must be provable.

## Options considered
| Option | Pros | Cons | Cost at $20/mo | Reversibility |
|---|---|---|---|---|
| **A. Pooled: shared DB/schema, `tenant_id` on every tenant-scoped table, Postgres RLS, tenant context from the auth token** | Cheapest; one migration path; simple ops; RLS gives DB-level defense in depth | Noisy-neighbour risk; isolation depends on correct RLS (mitigated by tests) | $0 extra | Medium: tenants can be moved out to dedicated DBs later |
| B. Schema per tenant | Stronger logical isolation | Migrations × N; connection/pool complexity; harder analytics | $0 extra, high ops | Medium |
| C. Database (or Neon project) per tenant | Strongest isolation; per-tenant residency | Free-tier project limits; migrations × N; cost grows per tenant | Breaks the budget beyond a few tenants | Hard |

## Recommendation
**Option A (pooled + RLS), with a per-tenant key hierarchy in the vault.**
- **Data:** every tenant-scoped table has a `tenant_id NOT NULL` column, FK to `tenants`, and an RLS policy keyed on
  `current_setting('app.tenant_id')`. The app sets this per transaction from the verified token. Platform-admin
  access uses a separate, audited role.
- **Vault:** KEK (KMS) → **per-tenant key** → per-subject data keys. Offboarding a tenant crypto-shreds the
  tenant key (subject to legal hold, FR-10.4).
- **Policy:** platform baseline + `tenants/<id>/` overlay in Git (ADR-0002). Operational settings (users, branding,
  contacts, notification preferences) live in the DB and are edited in the portal.
- **Default configuration (FR-10.2):** a new tenant gets the `na` region, the default pack bundle, platform
  thresholds, the decision template set, the default role set and notification defaults. Their overlay starts empty.
- **Identity:** IdP organizations map 1:1 to tenants. Roles are tenant-scoped, plus `platform_admin` (ADR-0010).
- **Audit:** per-tenant hash chains, plus a platform chain for platform-admin actions (ADR-0012).
- **Noisy neighbours:** per-tenant rate limits and LLM token budgets.
- **Admin portal (FR-10.1/10.3):**
  - Platform admins create, suspend or offboard tenants.
  - Tenant admins manage users, roles and branding, and open policy proposals (bot-PR flow).
  - Lives in `web` and the `api` `tenancy` module (ADR-0003).

## Consequences
- **Tenant-isolation test suite** (FR-10.5): every endpoint × role × cross-tenant object, plus RLS tests that run
  queries without the app layer. It's a hard CI gate.
- Every migration gets a lint check for `tenant_id` + an RLS policy on new tables.
- Analytics events carry `tenant_id` (not PII).
- Privacy roles: the tenant is the controller and the operator is the processor (ADR-0014).
- Cost: $0 extra. Per-tenant keys are data keys wrapped by the single KEK, not extra KMS keys.

## Questions for Balaji
1. Confirm Q2–Q5 in `docs/plan/questions.md` (config location, tighten-only guardrails, isolation model, privacy
   roles). Defaults apply unless you object.
2. Review batch: proposed for **batch 2** (alongside ADR-0006). Say if you'd rather see it with batch 1.

## Change log
- 2026-11-26: New ADR, created from decision D3.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
