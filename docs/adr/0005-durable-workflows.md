# ADR-0005: Durable workflow engine

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** FR-2.3, FR-6.x; PRD §8 durability

## Context
Onboarding runs from minutes to days: async vendor checks with webhooks, human review waits, nudges after 24h/7d,
retries and timeouts. State must survive deploys and crashes, and every step must be auditable.

## Options considered
| Option | Pros | Cons | Cost |
|---|---|---|---|
| **A. Temporal (Temporal Cloud in sandbox/prod; dev server locally)** | Durable execution, signals for human review, timers for nudges, retries, full event history; industry standard in fintech | New concept for contributors; managed service cost | Temporal Cloud has usage-based pricing; low at demo volume (verify current pricing) |
| B. Postgres-backed job queue + state machine (e.g. procrastinate/pg-boss style) | One less system; cheap | We rebuild timers, signals, retries, visibility; more bugs |
| C. Cloud-native (AWS Step Functions) | Managed, visual | Cloud lock-in; awkward local dev; per-transition cost |

## Recommendation
**Option A, Temporal.** One workflow per onboarding case; activities for LLM calls and each vendor; signals for merchant
input, vendor webhooks and analyst decisions; timers for activation nudges. Workflow code is deterministic; all I/O
in activities with explicit timeouts and retry policies.

## Consequences
- Excellent demo material (workflow history = audit narrative).
- Requires versioning discipline for workflow code changes (patching API).

## Questions for Balaji
1. OK with a Temporal Cloud account (or self-hosted Temporal in sandbox to save cost)?
