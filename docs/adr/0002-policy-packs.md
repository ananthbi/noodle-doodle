# ADR-0002: Policy packs as composable, versioned configuration

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 (M0–M1), 2026-11-29 (M2) · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 (gap fill, see change log)
- **Deciders:** Balaji (product owner); Claude Code (author)
- **Related:** PRD §5.3, §5.7, §5.10; FR-3.1–3.5, FR-7.x, FR-10.2–10.3; reference-prototype/packs; ADR-0001,
  ADR-0013, ADR-0016; decisions D3, D4, D5, D7

## Context
The platform must serve any industry in any supported region without code changes, and policy owners need to change
rules safely (simulate → approve → roll out → roll back). Three decisions shape this ADR:
- **Git is the source of truth (D4).**
- **The platform is multi-tenant**, and new tenants start from a default configuration (D3).
- **One `na` region covering US and CA**, the only launch region (D5, D7).

## Options considered
| Option | Pros | Cons | Cost | Reversibility |
|---|---|---|---|---|
| A. Hard-coded rules per region | Simple at first | Every market or vertical is an engineering project; no simulation | Low now, high later | Hard |
| B. OPA/Rego policies | Industry-standard engine; strong tooling | A second language for policy owners; harder simulation and explanations; extra runtime | $0 licence; more build effort | Medium |
| C. Commercial decisioning platform (Taktile, Alloy) | Mature UI | Lock-in; cost far beyond the $20/month budget; weak portfolio signal | $$$ | Hard |
| **D. YAML packs (region × industry × segment + global policy, plus tenant overlays), JSON-Schema validated, evaluated by a pure typed engine** | Readable by Risk/Product; diffable; simulation is just replay; explanations built in | We own the evaluator (small, 100% branch-tested) | $0 | Easy: a narrow evaluator interface allows an OPA backend later |

## Recommendation
**Option D**, proven in `reference-prototype/`.

**Composition.**
- Effective checks = `region.base_checks ∪ region.segment_checks[segment] ∪ industry.extra_checks ∪
  country.extra_checks`.
- Risk = pack weights + signal weights.
- Evaluation order: hard rules → thresholds → forced-review overrides.
- **Precedence is most-restrictive-wins:** prohibited > restricted/requires_review > forced-review signal >
  threshold tier. When packs conflict, the stricter value wins (lower threshold, more checks, smaller limit).

**Layering (multi-tenant).** `platform baseline` → `tenant overlay` → `proposal` (simulation only).
- A new tenant gets the platform baseline (its **default configuration**) with an empty overlay.
- Overlays may **tighten** freely. **Loosening** past platform guardrails needs a platform approver (Q3). Examples:
  raising `auto_approve_max` above the platform ceiling, un-restricting an industry, removing a base check.
- CI enforces the guardrails by comparing the composed tenant bundle with the baseline.

**Override semantics.** Explicit list operators replace implicit deep-merge:
`{add: [...]}`, `{remove: [...]}`, `{replace: [...]}`. A bare list is a validation error. The prototype's
`_deep_merge` silently replaced whole lists, so an override could drop a required check without anyone noticing.
Every proposal renders a validated, human-readable diff.

**Region model (D5).**
- One `na` region with `countries: [US, CA]`. Region and country IDs use ISO 3166-1 alpha-2 (the region uses a
  reserved code, `na`).
- The region keeps a small **per-country block** for values that can't be shared (Q6): `currency` (ISO 4217),
  `limits` in **integer minor units**, document labels (SSN/EIN vs SIN/BN), `kyb_provider` (Middesk for US, Persona
  for CA), and optional `extra_checks`. These aren't separate country packs.
- Unsupported countries go to the waitlist. The prototype's `uk`/`eu` packs leave the launch bundle and become
  studio demo proposals.

**Versioning and source of truth (D4).**
- Packs live in Git: `packs/` holds the platform baseline and `tenants/<id>/` holds overlays. CODEOWNERS covers
  both.
- A policy-studio approval opens a **bot PR**. CI validates the schema and guardrails, runs the simulation, attaches
  the report, signs the composed bundle (cosign `sign-blob`) and publishes it as an immutable artifact (baked into
  the image, or stored in R2).
- Each tenant's composed **bundle** is identified by its content hash plus a semver label.
- Each decision records that bundle hash.
- **Pinning:** a case pins the bundle hash at profile confirmation. Every later evaluation, including analyst
  decisions, uses the pinned bundle. Re-evaluating a case against a newer bundle is an explicit, audited event.
- **Rollout:** a flag activates a bundle per tenant, optionally to a percentage of new cases, so two versions can be
  live at once. Rollback flips the flag back to the previous signed bundle without a deploy.

**Expressiveness boundary.** v1 has no general expression language. Rules are **typed rule kinds** (e.g.
`volume_threshold → extra_check`, `channel → extra_check`, `signal → force_review`). A new rule kind or check type is
code (an executor, behind G2's "pack + optional executor"). The evaluator interface stays narrow so an OPA backend
can be added behind the same contract.

**Other schema fixes.** Post-review conditions (reserve %, payout hold) and decision templates move into packs. The
prototype hard-codes them.

## Consequences
- CODEOWNERS on `packs/` and `tenants/` (Risk + Product), plus four-eyes in the studio (approver ≠ author), give
  two independent controls.
- Property tests (Hypothesis):
  - Adding risk never produces a more permissive tier.
  - Restricted industries never auto-approve.
  - A tenant overlay can never be more permissive than the baseline without a platform-approval marker.
  - Replay with the pinned bundle is deterministic.
- The simulator uses the same engine as production, so there is no logic drift.
- Policy lead time (FR-7 / §12 metric < 1 day) depends on CI speed. The bot PR's pipeline must run in under
  30 minutes.
- Cost: $0. Bundles are small artifacts and CI runs on free public-repo runners.

## Questions for Balaji
1. ~~Launch regions?~~ Answered: US and Canada in one `na` region (D5, D7).
2. Confirm Q3 (tighten freely, loosen only with platform approval) and Q6 (per-country block inside `na`). Defaults
   apply unless you object.

## Change log
- 2026-11-26: Gap fill, recommendation unchanged. Added the tenant layering and guardrails (D3), Git source of truth
  with the bot-PR flow (D4), the `na` region with a per-country block (D5/D7), most-restrictive precedence, explicit
  list operators, per-case bundle pinning and percentage rollout, typed rule kinds, minor units and ISO codes.
- 2026-11-29: Extended to M2 by Balaji, unchanged. Q3 (tighten freely, loosen with platform approval) and Q6
  (per-country block inside `na`) confirmed. New pack field `policy.corroboration_required_industries`
  (ADR-0001 change log) follows the same overlay rules: tenants may add, removal needs platform approval.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Accepted for M2 by Balaji on 2026-11-29, unchanged.
