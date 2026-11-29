# ADR-0011: Latency budget and async agent architecture

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 · **Related:** PRD §8; standards §8

## Context
Requirement: API responses < 500 ms. LLM calls typically take 1–10 s and vendor checks seconds to hours, so a literal
"every response < 500 ms including the agent" is not achievable without making the agent useless. The requirement
must be interpreted precisely.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| A. Synchronous agent turns inside the request | Simple | Breaks 500 ms; ties up connections; fails under 1,000 sessions |
| **B. Async command/stream pattern: POST returns 202 + event cursor in < 300 ms; the workflow worker runs the agent/vendor steps; results stream to the client over SSE; vendor checks complete via webhooks** | Meets the SLO for every sync API; scales; resilient to slow vendors | More moving parts (mitigated by Temporal + Redis fan-out) |

## Recommendation
**Option B.** SLOs: sync APIs p95 < 500 ms / p99 < 1 s; agent ack < 300 ms; LLM first token p95 < 1.5 s; vendor checks
async with progress events. Latency budget per sync request is defined in the standards (§8). Capacity plan:
1,000 sessions × 1 turn / 20 s ≈ 50 turns/s peak → worker autoscaling on task-queue depth, LLM rate-limit tier
sized accordingly, prompt caching, and offline fallback under provider throttling.

## Consequences
- k6 tests measure sync endpoints and SSE separately; CI gate on p95.
- Product copy must set expectations for async checks ("usually under a minute").

## Questions for Balaji
1. Confirm the SLO interpretation above (sync APIs < 500 ms; agent responses streamed) is what you intend.

## Revision 2026-11-26 (budget $20/mo, multi-tenancy, US/CA)
- **SLO wording (cold starts at $20/month):** the sync API p95 < 500 ms / p99 < 1 s SLO applies to the **warm path**. **Cold-start latency is a separate SLI** (target p95 ≤ 3 s for the first request after idle), measured and reported on its own. (Answers question 1, with that refinement.)
- **Expected latencies** (co-located region; verify in the M0 spike): warm sync p95 ~50–150 ms; first request after idle ~0.5–1.5 s with `api`/`vault` kept warm (~1.5–3.5 s if everything scales to zero); first LLM token ~1.5 s warm, ~2–3 s cold.
- **Demo mode:** a scheduled warmer before planned demos.
- **Capacity evidence:** k6 at 1,000 sessions runs against the ephemeral CI stack (ADR-0007). That proves the design and code paths, not prod capacity, and the reports say so.
- LLM capacity at peak (~50 turns/s) is a design target. The $20 budget caps real spend, so load tests use the offline provider and a latency-injecting mock.
- Policy simulations run on the worker (ADR-0003), outside the sync latency budget.

## Change log
- 2026-11-26: Gap fill for D1; recommendation unchanged.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
