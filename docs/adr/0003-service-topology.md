# ADR-0003: Service topology: modular core + isolated vault and worker

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** PRD §8; standards §5–7

## Context
Requirements ask for microservices to fintech standards, at a scale of 1,000+ concurrent sessions and 10K merchants.
That scale is modest; the strongest reasons to split services here are **security boundaries** (PII), **different
runtime profiles** (long-running workflows vs. request/response), and **independent scaling**.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| A. Monolith | Fastest to build | PII blast radius; workflows compete with API latency |
| B. Fine-grained microservices (8–12: intake, verify, policy, integrate, activation, studio, …) | Looks enterprise | Distributed-systems overhead with no scaling need; slower delivery; more failure modes |
| **C. 4 deployables: `web` (Next.js), `api` (modular core: cases, sessions/SSE, webhooks ingress, studio, reviewer), `worker` (durable workflows: agents + vendor calls), `vault` (PII + documents, isolated network/DB/KMS); `policy` as a shared pure package** | Clear security boundary; API latency isolated from slow work; small ops surface; modules can be extracted later | Requires module discipline inside `api` |

## Recommendation
**Option C.** Modules inside `api` keep strict boundaries (separate packages, no cross-module DB access) so any of them
can be extracted when a real scaling or team need appears. Inter-service calls use mTLS; the vault is reachable only
from `api` and `worker` with workload identity and per-purpose scopes.

## Consequences
- The fintech-grade signal is in the vault isolation, contracts and pipeline, not the service count.
- Load tests (ADR-0011) validate that 4 deployables meet the NFRs; the extraction criteria are documented.

## Questions for Balaji
1. OK with 4 deployables, rather than a larger microservice count, for interview storytelling? (Recommended: yes, and
   explain *why* as a principal-level judgment call.)
