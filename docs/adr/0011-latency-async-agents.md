# ADR-0011: Latency budget and async agent architecture

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** PRD §8; standards §8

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
