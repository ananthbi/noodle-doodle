# ADR-0009: API, webhook and event standards

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** standards §5

## Context
Fintech-grade APIs need predictable semantics for retries, errors, versioning and integrations.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| **A. REST + OpenAPI 3.1, spec-first; RFC 9457 errors; Idempotency-Key; cursor pagination; Standard Webhooks; CloudEvents 1.0 events; SSE for streaming** | Most interoperable; best tooling; matches payment-industry norms | Some verbosity |
| B. GraphQL for frontend + REST for integrations | Flexible queries | Two paradigms; caching/authz complexity |
| C. gRPC internally | Performance, strong contracts | Little benefit at this scale; browser needs a gateway |

## Recommendation
**Option A** for all external and internal HTTP APIs. Internal calls also use OpenAPI-generated clients over mTLS. Event
types are versioned (`com.onboardkit.<entity>.<event>.v1`) with JSON Schemas in `packages/contracts`.

## Consequences
- Spectral lint rules encode the standards (problem+json, idempotency headers on POST, pagination shape).
- Schemathesis runs against every PR.

## Questions for Balaji
None. Standard choice.
