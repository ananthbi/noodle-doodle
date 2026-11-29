# ADR-0012: Observability and tamper-evident audit

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 · **Related:** standards §6, §10; PRD G4

## Context
We need SLO monitoring, agent-step visibility, cost tracking, and an audit trail that proves who decided what under
which policy, without leaking PII into telemetry.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| **A. OpenTelemetry everywhere → Grafana Cloud (traces/metrics/logs, free tier to start) + Sentry for errors; audit as an append-only, hash-chained Postgres table with periodic anchoring (hash published to object storage with object lock)** | Vendor-neutral instrumentation; low cost; audit is verifiable | Two observability vendors |
| B. Cloud-native (CloudWatch/X-Ray) | One vendor | Weaker agent/LLM analytics; lock-in |
| C. Datadog | Excellent UX | Cost at any meaningful volume |

## Recommendation
**Option A.** PII redaction in the logging pipeline at source (allowlist fields, not blocklist). Agent spans carry
model, tokens, cost, latency, validation outcome and fallback flag. A daily job verifies the audit chain and alerts
on breaks; the anchor hash in object-locked storage (WORM) makes tampering detectable even by DB admins.

## Questions for Balaji
None blocking.

## Revision 2026-11-26 (budget $20/mo, multi-tenancy, US/CA)
- **At $0:** Grafana Cloud free tier (traces, metrics, logs) + Sentry free tier, both with PII scrubbing. Sampling is tuned to stay within free quotas.
- **Audit anchoring without S3 Object Lock:** daily chain-head hashes go to an R2 bucket with a retention lock (verify availability) **and** to a public Git tag/release in the public repo. Both are free, and the public anchor makes tampering detectable even by operators.
- **Per-tenant audit chains**, plus a platform chain for platform-admin actions (ADR-0016).

## Consequences
- The daily verification job runs on GitHub Actions cron (free) and alerts on any chain break.
- The audit log is covered by the core DB backups (ADR-0006, R0).

## Change log
- 2026-11-26: Gap fill for D1/D3; recommendation unchanged.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
