# ADR-0009: API, webhook and event standards

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 · **Related:** standards §5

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

## Revision 2026-11-26 (budget $20/mo, multi-tenancy, US/CA)
- **Tenancy (ADR-0016):** for merchant and staff APIs, tenant context comes from the token, never from a client-supplied header or path. Platform-admin APIs live under `/v1/admin/tenants/...`. CloudEvents carry a `tenantid` extension attribute.
- Spectral rules add: no `tenant_id` in request bodies of tenant-scoped endpoints (prevents mass assignment across tenants).

## Change log
- 2026-11-26: Gap fill for D3; recommendation unchanged.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
