# ADR-0005: Durable workflow engine

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 (⚠ recommendation changed, see change log)
- **Deciders:** Balaji (product owner); Claude Code (author)
- **Related:** FR-2.3, FR-6.x, FR-7.2; PRD §8 durability; ADR-0003, ADR-0006, ADR-0007, ADR-0011; decision D1

## Context
Onboarding runs from minutes to days: async vendor checks with webhooks, human review waits, nudges after 24h/7d,
retries and timeouts. State must survive deploys and crashes, and every step must be auditable. **New constraint:**
$20/month total infra (D1), with the worker scaling to zero so the free-tier Postgres can suspend.

## Options considered
| Option | Pros | Cons | Cost (verify at setup) | Reversibility |
|---|---|---|---|---|
| A. Temporal Cloud (dev server locally) | Durable execution, signals, timers, retries, full event history; fintech standard | New concept; managed cost far above budget | Usage-based with a monthly minimum well above $20 | Medium (workflow code is Temporal-specific) |
| A2. Self-hosted Temporal | Same features | Always-on server (~1 GB RAM) + its own DB; ops burden | ~$6–10/mo always-on; would stop Neon suspending | Medium |
| **B. Postgres-backed durable execution library in our worker (DBOS Transact, open source)** | No extra service or vendor; state lives in our Postgres (covered by our backups); durable steps, durable sleep, events/signals (`send`/`recv`), queues, idempotency; trivial local dev | Younger ecosystem than Temporal; less built-in visibility UI; Python-only for workflow code (fine per ADR-0004) | **$0** | Medium: activities are plain functions, so porting to Temporal is mostly re-wrapping |
| B2. Inngest (managed, free tier) | Steps, sleeps, waitForEvent, nice UI; scale-to-zero friendly (push-based) | Another vendor and sub-processor; free-tier run limits; workflow state outside our DB | $0 at demo volume (verify limits) | Medium |
| C. AWS Step Functions | Managed, visual | Cloud lock-in; awkward local dev; conflicts with ADR-0007's PaaS choice | Per-transition | Hard |

## Recommendation
**Option B: DBOS Transact in `worker`**, with **Temporal as the documented upgrade path** when budget and scale
justify it.
- One workflow per onboarding case. Steps for LLM calls, each vendor call and fetcher calls.
- **Events/signals** for merchant input, vendor webhooks (from `api` ingress) and analyst decisions.
- **Durable sleeps** for activation nudges.
- Workflow code is deterministic. All I/O happens in steps with explicit timeouts, retry policies and idempotency
  keys.

**Scale-to-zero wake design.**
- `worker` is stopped when idle.
- `api` wakes it on enqueue: a private request to the auto-start endpoint.
- A cron (GitHub Actions schedule or a platform scheduled machine) wakes it every 15 minutes, so durable sleeps
  (24h/7d nudges) fire within about 15 minutes of their due time.
- On startup DBOS recovers pending workflows, so nothing is lost.

**Audit and visibility.** Each step transition writes to the hash-chained audit log (ADR-0012). The workflow-state
tables are queryable from the reviewer console, which recovers most of Temporal's "history as audit narrative".

## Consequences
- Workflow versioning: DBOS application versions plus a rule to keep old workflow code paths until in-flight
  workflows drain. This is documented in a runbook.
- Contract tests cover webhook → event delivery and timeout → T3 (fail closed, ADR-0001).
- Steps are kept engine-agnostic (plain async functions with typed inputs), so a later move to Temporal stays cheap.
- Cost: $0 against the $20 budget, versus the original recommendation's Temporal Cloud bill.

## Questions for Balaji
1. ~~Temporal Cloud account or self-hosted?~~ Superseded by the $20 budget. Confirm DBOS (B) over Inngest (B2):
   DBOS keeps workflow state inside our DB and adds no new sub-processor.

## Change log
- 2026-11-26: ⚠ **Recommendation changed from A (Temporal Cloud) to B (DBOS Transact)**. Temporal Cloud's monthly
  cost alone exceeds the $20/month budget (D1). Self-hosted Temporal needs an always-on server that would also stop
  Neon from suspending. Temporal stays as the upgrade path. Added the scale-to-zero wake design.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
