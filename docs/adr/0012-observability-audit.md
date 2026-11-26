# ADR-0012: Observability and tamper-evident audit

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** standards §6, §10; PRD G4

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
