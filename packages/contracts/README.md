# packages/contracts

The shared, spec-first contracts for OnboardKit M0–M1. Every lane builds against these files. The Contracts lane
owns them. After M0 they're **frozen**: any change needs a note in `docs/plan/coordination.md` and a version bump
following the rules below.

| Path | Contract | Consumers |
|---|---|---|
| `openapi.yaml` | OpenAPI 3.1 for the public `api` (C-2) | `services/api` (implementation), `apps/web` (openapi-typescript types), `tests/contract` (Schemathesis), `tests/load` |
| `.spectral.yaml` | Lint rules encoding ADR-0009 | CI PR gate |
| `events/*.schema.json` | CloudEvents 1.0 envelope + data schemas (C-3) | `worker`/`api` producers, `case_events.payload`, future consumers |
| `packs/*.schema.json` | Policy pack, overlay and proposal schemas (C-4) | `onboardkit_policy` loader + `python -m onboardkit_policy validate`, CI guardrail job |
| `db/schema.sql` | Reference DDL for the core and vault DBs (C-5) | Alembic migrations in `packages/core` and `services/vault`; RLS tests |

Narrative for the data model: [`docs/architecture/data-model.md`](../../docs/architecture/data-model.md).

## OpenAPI (`openapi.yaml`)

- Endpoints: sessions, case messages/confirm/claim/view, SSE events, vendor webhooks, admin tenants, `/healthz`,
  `/readyz`. The internal `vault` and `fetcher` HTTP APIs are defined in the brief and aren't public. They'll get
  their own spec files when they're generated from code.
- Errors: RFC 9457 `application/problem+json` (https://www.rfc-editor.org/rfc/rfc9457). Clients branch on `code`
  (enum `ProblemCode`). `type` is `https://onboardkit.example/problems/<code>`. The `.example` TLD is reserved
  (RFC 2606) and is a placeholder until a docs domain exists.
- Idempotency: `Idempotency-Key` is required on every mutating POST except vendor webhooks, which de-duplicate on
  the vendor event id. Status codes follow draft-ietf-httpapi-idempotency-key-header: 400 missing, 422 reused with a
  different body, 409 in progress.
- Auth: `sessionBearer` (merchant session JWT, claims listed in the spec) and `staffBearer` (OIDC,
  `platform_admin`). Tenant context **always** comes from the token. Spectral rejects `tenant_id` in non-admin
  request bodies.
- SSE: `GET /v1/cases/{case_id}/events`, resumable with `Last-Event-ID` or `?cursor=`. Event payloads are the
  `CaseStreamEvent` union, discriminated on `type`. Native `EventSource` can't send `Authorization`, so the web
  client uses a fetch-based SSE reader. Tokens in query strings are rejected.
- Lint: `npx --yes @stoplight/spectral-cli@6 lint packages/contracts/openapi.yaml --ruleset packages/contracts/.spectral.yaml`.
  Custom rules (prefix `okit-`):
  - problem+json on all 4xx/5xx
  - required Idempotency-Key on POST, with exemptions allowed only under `/v1/webhooks/`
  - no `tenant_id` in tenant-scoped bodies
  - lowerCamelCase operationIds
  - explicit `security` on every `/v1` operation

## CloudEvents (`events/`)

- Envelope: `cloudevent-envelope.schema.json`, profiling CloudEvents 1.0
  (https://github.com/cloudevents/spec/blob/v1.0.2/cloudevents/spec.md).
  - `specversion` `1.0`.
  - `id` = `evt_<uuidv7>`, unique per source. Retries reuse it, so consumers de-duplicate on `(source, id)`.
  - `source` = `/onboardkit/<service>`.
  - `type` = `com.onboardkit.<entity>.<event>.v<major>`.
  - `subject` = case id. `time` is RFC 3339 UTC.
  - `datacontenttype` = `application/json`. `dataschema` = the absolute URI of the event's `#/$defs/data`.
  - Extension `tenantid` is required. `traceparent` is optional. Extension names are lowercase alphanumeric and
    at most 20 characters, per the spec.
- Types in M1: `case.created`, `profile.drafted`, `profile.confirmed`, `check.completed`, `case.decided`,
  `payment.completed`, `case.live` (one `*.v1.schema.json` each). The api produces `case.created`; the worker
  produces the rest. M2 adds `review.queued` and `appeal.opened` (worker) and `review.assigned`,
  `review.decided`, `case.appealed` and `appeal.decided` (api).
- **No PII, by construction:** every `data` schema sets `additionalProperties: false` and contains only ids, codes,
  enums and numbers. There are no names, emails, addresses, URLs, business descriptions, message text or vendor
  payloads.
- Cross-file `$ref`s are relative to each schema's `$id` (`https://onboardkit.example/schemas/events/...`).
  Validators must register every file in a `referencing` registry by `$id`. Nothing is fetched over the network.

## Packs (`packs/`)

| Schema | Validates | File location (Policy lane) |
|---|---|---|
| `region.schema.json` | One region with a per-country block (`na`: US, CA) | `packs/regions/na.yaml` |
| `industry.schema.json` | One industry (8 + `_unknown`) | `packs/industries/*.yaml` |
| `segment.schema.json` | One segment (`sole_prop`, `smb`, `enterprise`) | `packs/segments/*.yaml` |
| `integrations.schema.json` | Integration catalog | `packs/integrations.yaml` |
| `policy.schema.json` | Global policy: thresholds, signals, `sanctions.review_min_score` / `auto_decline_min_score`, conditions, decision templates | `packs/policy.yaml` |
| `overlay-patch.schema.json` | Patch with explicit list operators `add` / `remove` / `replace` (bare lists rejected) | referenced by the two below |
| `tenant-overlay.schema.json` | `tenants/<id>/overlay.yaml`, including the `platform_approved` marker + `approval` | `tenants/ten_default/overlay.yaml` |
| `proposal.schema.json` | Simulation-only proposals (`changes` and/or `new_packs`) | `packs/proposals/*.yaml` (uk/eu demos) |

- Every pack file starts with `schema_version: 1`.
- Money in packs is integer minor units (`limits_minor`). Currencies are ISO 4217 and countries ISO 3166-1 alpha-2.
- JSON Schema can't express cross-field rules, so the validator CLI enforces them. Examples:
  `auto_approve_max <= conditional_max`, `review_min_score < auto_decline_min_score`, unique integration ids,
  referenced templates exist, and overlay guardrails (tighten-only unless `platform_approved`). These rules are
  listed in each schema's `description`.

## Versioning rules

1. **OpenAPI** `info.version` is semver. Within `/v1`, only additive changes are allowed:
   - new endpoints
   - new optional request fields
   - new response fields
   - new enum values on response-only enums
   - new `ProblemCode`s
   - new SSE event types (clients must ignore unknown `type`s)

   Removing or renaming anything, making a field required, or tightening validation is breaking. Breaking changes
   need a `/v2` path (or a new operation), with `Deprecation`/`Sunset` headers on the old one. Pre-1.0 (`0.x`),
   breaking changes are still recorded in `coordination.md` and bump the minor version.
2. **Events:** the major version is in the type (`.v1`). Additive optional `data` fields need a coordinated
   consumer update first, because `data` is `additionalProperties: false`. Any removal, rename or semantic change
   means a new type `.v2`, and producers dual-publish during migration. Schema files are immutable once released;
   a new version is a new file.
3. **Packs:** `schema_version` bumps only on a breaking format change, and the loader supports N and N-1 during
   migration. Pack **content** versions are separate (`policy.version` semver + bundle hash, ADR-0002).
4. **DB:** `schema.sql` changes ship in the same PR as the Alembic migration that implements them. Migrations
   are forward-only and expand-then-contract.
5. Every contract change: a PR touching `packages/contracts/**` plus a dated entry in
   `docs/plan/coordination.md`.

## Latency budget: warm synchronous paths (ADR-0011, PRD §8)

Target: p95 < 500 ms on every sync endpoint, and < 300 ms for command acks. The budget below is per request,
with api, Postgres and Redis co-located in one region. These are estimates to check in the M0 spike and the k6
smoke, not measurements.

| Step | `POST /messages` (ack) | `POST /confirm` | `GET /cases/{id}` | `POST /webhooks/{vendor}` |
|---|---|---|---|---|
| Ingress + TLS (Fly proxy) | 10–30 ms | 10–30 ms | 10–30 ms | 10–30 ms |
| JWT verify + authz + set tenant context | < 2 ms | < 2 ms | < 2 ms | n/a |
| Signature verify | n/a | n/a | n/a | < 1 ms HMAC (mock/Persona); PayPal sandbox verify API call 150–400 ms |
| Idempotency row insert / lookup | 3–10 ms | 3–10 ms | n/a | dedupe insert 3–10 ms |
| Domain writes (message/event rows, seq alloc) | 5–15 ms | 5–15 ms | 3–10 ms reads (3 queries) | resolve ref + receipt 5–15 ms |
| DBOS enqueue / `send` (DB write) | 5–15 ms | 5–15 ms | n/a | 5–15 ms |
| Commit + Redis publish | 3–10 ms | 3–10 ms | n/a | 3–10 ms |
| **Expected p95 (warm)** | **~40–90 ms** | **~40–90 ms** | **~20–50 ms** | **~30–80 ms mock; ~200–500 ms PayPal sandbox** |

- No LLM or vendor call is ever on a merchant-facing sync path. Agents run in the worker, and results stream over
  SSE.
- The PayPal webhook is server-to-server and isn't covered by the merchant-facing SLO. If its verify call pushes
  p95 over budget, the fallback is to persist the receipt and verify in a worker step **before** any `send`, so
  nothing acts on unverified input.
- Cold starts are a separate SLI (p95 ≤ 3 s, ADR-0011 revision).
