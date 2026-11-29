# ADR-0004: Languages and frameworks

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 · **Related:** PRD §8; standards §5, §9

## Context
Needs: a high-quality merchant UX (streaming chat, accessible forms, reviewer console), typed contracts, strong
LLM/agent ecosystem, and fast iteration by Claude Code subagents.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| **A. Frontend Next.js (App Router, React, TypeScript, Tailwind, shadcn/ui); backend Python 3.12 + FastAPI + Pydantic v2 + SQLAlchemy 2 (async) + Alembic** | Best-in-class UI stack; Python leads for agents/evals/data; Pydantic ↔ JSON Schema ↔ OpenAPI; reference prototype is Python | Two languages; types bridged via OpenAPI codegen |
| B. TypeScript end to end (Next.js + NestJS/Fastify, Drizzle/Prisma) | One language, shared types | Weaker eval/data tooling; prototype rewrite |
| C. Go backend | Performance, small images | Slower iteration on agent logic; overkill for this scale |

## Recommendation
**Option A.** Contracts generated from OpenAPI 3.1 into TypeScript (openapi-typescript) keep the boundary typed. uv for
Python dependency management; pnpm for JS. Testing: pytest + Hypothesis + Testcontainers; Vitest; Playwright; k6.

## Consequences
- Codegen step in CI; contract drift fails the build.
- Python async discipline required (no blocking I/O in request handlers).

## Questions for Balaji
1. Any preference for showcasing TypeScript end to end instead? (Recommendation stays Python + TS.)

## Revision 2026-11-26 (budget $20/mo, multi-tenancy, US/CA)
- Pin **Python 3.12** in the services. The prototype's local venv is 3.9; that's irrelevant because the prototype is throwaway.
- DBOS Transact (ADR-0005) is a Python library, which reinforces option A.
- Cold-start budget (ADR-0011): keep import time small (lazy imports for heavy SDKs) because services scale to zero.

## Change log
- 2026-11-26: Consistency only; recommendation unchanged.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
