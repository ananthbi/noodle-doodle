# Backlog and build brief: M0 Foundations + M1 Happy path (J1)

Status: approved by Balaji to execute (2026-11-26). Accepted ADRs in scope: 0001–0013, 0016. **Proposed (do not
build their features):** 0014 (DSAR, retention, ADMT notices = M4) and 0015 (full eval/red-team suites = M2). M1
still applies the baseline standards: no PII in logs or LLM calls, vault tokenization, and fail closed.

This file is the **single source of shared conventions** for every lane. If you need to change an interface here,
write a note in `docs/plan/coordination.md`. Don't silently diverge.

## Goals
- **M0 exit:** the pipeline is green on GitHub; all five services and `web` build into images and start in Docker
  Compose; contracts are merged; `/healthz` responds everywhere; the deploy job exists (it is skipped when the
  `FLY_API_TOKEN` secret is absent).
- **M1 exit:** **J1 E2E is green in CI.** A US sole-prop candle maker (fixture `instagram.com/mayaslowburn`) chats →
  the draft profile is confirmed → checks run (identity, sanctions, web_presence, tax_id via vendor mocks) → policy
  says T1 → a payment link is recommended → a sandbox payment arrives by verified webhook → LIVE, and TTFT is
  recorded. It runs on the default tenant, with the hash-chained audit verified. Load smoke: p95 < 500 ms on sync
  endpoints at 100 sessions in CI.
- There are no real vendor keys yet, so every vendor runs behind a provider interface with a **contract-tested
  mock** (`VENDOR_MODE=mock`, the default). Real sandbox adapters are implemented and selected with
  `VENDOR_MODE=sandbox` plus keys (PRD §7).

## Toolchain (pinned)
- Python **3.12**, **uv** workspace at the repo root (`pyproject.toml` with `[tool.uv.workspace]`). FastAPI,
  Pydantic v2, SQLAlchemy 2 async + asyncpg, Alembic, httpx, structlog, OpenTelemetry. Tests: pytest, pytest-asyncio,
  hypothesis. Lint and types: ruff (format + lint), mypy `--strict` on packages.
- Durable workflows: **DBOS Transact** (`dbos` on PyPI), ADR-0005.
- Web: Node 24, **pnpm 9.15.0** (run as `npx pnpm@9.15.0`), Next.js 15 App Router, TypeScript strict, Tailwind,
  openapi-typescript, Vitest, Playwright.
- Local machine note (Claude Code): there's no Docker locally. Unit tests must run **without** Postgres or Redis
  (use fakes or sqlite where a test needs a DB). Tests that need real Postgres or Redis are marked
  `@pytest.mark.integration` and run in CI against service containers. uv lives at
  `/private/tmp/claude-501/-Users-balajiananthanpillai--claude-spares-spare-j0SBdj/3ff8e4b0-2450-4dfe-a278-cb4d604944c2/scratchpad/tools/bin/uv`.

## Repository layout and lane ownership
| Path | Owner lane |
|---|---|
| `pyproject.toml` (workspace root), `packages/contracts/**`, `.env.example`, `docs/architecture/**` | **Contracts** (first, then frozen; changes need a coordination note) |
| `packages/policy/**` (`onboardkit_policy`), `packs/**`, `tenants/**` | **Policy** |
| `packages/core/**` (`onboardkit_core`: settings, db models, Alembic migrations, tenancy context, audit chain, case events, auth/JWT), `services/api/**` (`onboardkit_api`) | **Core/API** |
| `services/vault/**` (`onboardkit_vault`), `services/fetcher/**` (`onboardkit_fetcher`), `packages/providers/**` (`onboardkit_providers`: vendor protocols, real adapters, mocks, `mockserver`) | **Vault/Fetcher/Providers** |
| `packages/agents/**` (`onboardkit_agents`), `services/worker/**` (`onboardkit_worker`) | **Agents/Worker** |
| `apps/web/**` (except its Dockerfile) | **Frontend** |
| `.github/**`, `infra/**`, `docker-compose.yml`, `Makefile`, every `Dockerfile`, `CODEOWNERS`, `.gitleaks.toml`, `renovate.json` | **Platform** |
| `tests/e2e/**`, `tests/load/**`, `tests/contract/**` | **QA** |

## Shared conventions
- IDs: prefixed UUIDv7 strings (`ten_`, `case_`, `mrc_`, `evt_`, `tok_`). Timestamps RFC 3339 UTC. Money: integer
  minor units + ISO 4217. Countries: ISO 3166-1 alpha-2.
- Errors: RFC 9457 `application/problem+json`. Every mutating POST takes `Idempotency-Key`.
- Every tenant-scoped table has `tenant_id NOT NULL` + an RLS policy on `current_setting('app.tenant_id')`. The
  default tenant `ten_default` is seeded by migration.
- Logs: structlog JSON with an **allowlist** of fields. Never log message text, profile free text, tokens' plaintext
  or vendor payloads.
- Env vars: `ENV` (local|test|sandbox|prod), `DATABASE_URL`, `VAULT_DATABASE_URL`, `REDIS_URL`, `VAULT_URL`,
  `FETCHER_URL`, `VAULT_API_SECRET` / `VAULT_WORKER_SECRET` / `FETCHER_INTERNAL_SECRET` (HMAC keys for internal service tokens: one per caller at the vault, one for the fetcher; the fetcher never holds a vault key), `SESSION_JWT_SECRET`, `OIDC_ISSUER`,
  `OIDC_AUDIENCE`, `LLM_PROVIDER` (offline|anthropic, default offline), `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`
  (default `claude-haiku-5-5`), `VENDOR_MODE` (mock|sandbox), `MOCK_VENDOR_URL`, `PERSONA_API_KEY`,
  `OPENSANCTIONS_API_KEY`, `PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET`, `PAYPAL_WEBHOOK_ID`, `DEV_KEK_B64`,
  `PACKS_DIR`, `TENANTS_DIR`, `WEB_ORIGIN`, `OTEL_EXPORTER_OTLP_ENDPOINT`.
- Ports (compose): web 3000 · api 8000 · vault 8100 · fetcher 8200 · worker health 8300 · mock vendors 8900 ·
  postgres 5432 (DBs `onboardkit`, `onboardkit_vault`) · redis 6379.
- Internal calls (`api`/`worker` → `vault`/`fetcher`) carry `Authorization: Bearer <internal token>`, a short-lived
  HS256 JWT with claims `sub` = calling service and `aud` = target service, signed with the caller's vault key (`VAULT_API_SECRET` or `VAULT_WORKER_SECRET`; the vault requires `sub` to match the key) or with `FETCHER_INTERNAL_SECRET`.
  This is the M1 stand-in for workload identity. App-level mTLS at the vault boundary is a later hardening task
  (ADR-0003).

## Key interfaces (implement exactly; types live where noted)
**`onboardkit_policy`** (pure, no I/O except reading pack files):
- Models: `MerchantProfile`, `CheckResult`, `Signal`, `Decision`, `Tier` (`T1_AUTO_APPROVE`, `T2_CONDITIONAL`,
  `T3_REVIEW`, `DECLINE`), `EffectivePolicy`, `Bundle`.
- `load_bundle(packs_dir, tenant_dir | None) -> Bundle`. `bundle.hash` is the sha256 of the canonical composed JSON;
  `bundle.version` is `"<semver>+<hash[:12]>"`.
- `compose(bundle, profile) -> EffectivePolicy | Unsupported` (`Unsupported` → waitlist).
- `decide(bundle, eff, checks, signals) -> Decision`, implementing ADR-0001/0002: most-restrictive-wins; a failed
  non-legal check → T3; auto-decline only on `legal_prohibition` (strong sanctions match per pack thresholds, or a
  prohibited industry with `profile.confirmed`); errors → T3.
- `apply_overlay(base, overlay)` with list operators `add`/`remove`/`replace`, plus guardrail checks
  (tighten-only unless `platform_approved: true`).
- Packs: one region `na`, countries `US` and `CA`, with a per-country block (currency, limits_minor, documents,
  kyb_provider, extra_checks). Port the 8 industries + `_unknown`, the 3 segments, the integrations, and the global
  policy from `reference-prototype/packs` into the new JSON-Schema-valid format. `uk`/`eu` go to
  `packs/proposals/` as studio demo proposals.

**`onboardkit_providers`:**
- Protocols:
  - `KycProvider.create_inquiry(case_id, tenant_id) -> InquiryRef(id, hosted_url)` and
    `get_inquiry(id) -> CheckResult`
  - `SanctionsProvider.screen(subject: ScreeningSubject) -> CheckResult` (with `match_score`)
  - `KybProvider.verify(...)`
  - `PaymentsProvider.create_test_order(case_id, amount_minor, currency) -> PaymentArtifact(order_id, approve_url)`
  - `verify_webhook(headers, body) -> bool`
  - `WebPresence` is computed from the fetcher result
- Real adapters (Persona, OpenSanctions `/match`, Middesk, PayPal Orders v2) use httpx with timeouts, retries and
  idempotency keys. Mocks are deterministic, using trigger values the way the vendors' sandboxes do: a name
  containing `volkov trading` → strong sanctions match.
- `onboardkit_providers.mockserver`: a FastAPI app on 8900 that emulates the vendor HTTP APIs and can fire signed
  webhooks back to `api` (used by compose and E2E).

**`vault` HTTP (internal only):**
- `POST /internal/v1/tokens {tenant_id, subject_id, field, value} → {token}`
- `POST /internal/v1/reveal {token, purpose} → {value}` (audited, purpose allowlist)
- `POST /internal/v1/forward {tenant_id, vendor, operation, tokens{}, params{}} → {vendor_response (PII-stripped)}`
- `DELETE /internal/v1/subjects/{tenant_id}/{subject_id}` (crypto-shred)
- `/healthz`
- Envelope encryption: KEK (`DEV_KEK_B64` locally; a KMS adapter interface for later) → per-tenant key →
  per-subject data key, AES-256-GCM.

**`fetcher` HTTP (internal only):** `POST /internal/v1/fetch {url} → {requested_url, final_url, status, text,
content_sha256, truncated, blocked_reason}`. It blocks private, loopback, link-local and metadata IPs, pins the
resolved IP (DNS-rebinding defense), caps redirects, size and time, allows only text/html and text/plain, does no
JS, and converts HTML to text. Test/local mode adds an option to serve `reference-prototype/fixtures/sites.json`
offline (`FETCHER_FIXTURES`).

**`onboardkit_agents`:**
- `LLMProvider.structured(system, messages, schema: type[BaseModel], max_tokens) -> BaseModel`.
- `OfflineProvider` is deterministic: a port of the prototype heuristics, based on keywords from the packs.
- `AnthropicProvider` uses the official `anthropic` SDK with tool-use structured output.
- `IntakeAgent.draft(text, web: FencedContent | None) -> ProfileDraft`. `ProfileDraft` has **no** decision, tier or
  score fields; a schema test enforces this.
- `scan_injection(text) -> list[Signal]`; untrusted content is fenced and size-capped.
- `rank_integrations(profile, catalog)`.
- Decision copy comes from templates only (FR-1.7).

**`onboardkit_worker` (DBOS):** one workflow per case, `onboarding_workflow(case_id)`:
1. intake (fetch → scan → draft)
2. emit `profile.drafted`
3. `recv("merchant.confirmed")`
4. compose + pin the bundle hash on the case
5. run checks as steps: kyc via inquiry, sanctions via `vault.forward`, web_presence, tax_id inside the Persona
   inquiry
6. `decide` → persist the Decision + audit
7. if T1/T2: rank integrations, create the test order, `recv("payment.completed")` (with a timeout) → LIVE, record
   TTFT
8. if T3: park in review (M2)

Every step is idempotent. Case events go to the `case_events` table and are published to Redis channel
`case:{case_id}`.

**`api` (OpenAPI in `packages/contracts/openapi.yaml`):**
- `POST /v1/sessions` (anonymous merchant session → case + session JWT)
- `POST /v1/cases/{case_id}/messages` (202 + `event_cursor`)
- `POST /v1/cases/{case_id}/confirm`
- `POST /v1/cases/{case_id}/claim` (email magic-link stub; logs the link in local/test)
- `GET /v1/cases/{case_id}`
- `GET /v1/cases/{case_id}/events` (SSE, `Last-Event-ID`)
- `POST /v1/webhooks/{vendor}` (verified, idempotent → DBOS `send`)
- `GET/POST /v1/admin/tenants` (platform_admin, minimal for M0)
- `GET /healthz`, `GET /readyz`

The api enqueues and signals workflows with the DBOS client. Authz middleware sets the RLS tenant context.

## Task list (≤ 1 day each; P0 unless noted)
| ID | Task | Lane | Depends on |
|---|---|---|---|
| C-1 | uv workspace root, `.env.example`, contracts README | Contracts | none |
| C-2 | OpenAPI 3.1 for the API above (problem+json, Idempotency-Key, cursor shapes, SSE event types) | Contracts | C-1 |
| C-3 | CloudEvents JSON Schemas: `case.created`, `profile.drafted`, `profile.confirmed`, `check.completed`, `case.decided`, `payment.completed`, `case.live` (`com.onboardkit.<entity>.<event>.v1`, `tenantid` extension) | Contracts | C-1 |
| C-4 | Pack JSON Schemas (region with country block, industry, segment, integrations, policy, tenant overlay, proposal) | Contracts | C-1 |
| C-5 | DB schema reference `packages/contracts/db/schema.sql` + `docs/architecture/data-model.md` (tenants, cases, case_events, decisions, audit_log, idempotency_keys; vault: tenant_keys, subject_keys, secrets) | Contracts | C-1 |
| P-1 | Policy engine + overlay + guardrails, 100% branch coverage, Hypothesis monotonicity tests | Policy | C-4 |
| P-2 | Port packs to `na` (US/CA), the default tenant overlay, proposals; validator CLI `python -m onboardkit_policy validate` | Policy | C-4 |
| B-1 | Core: settings, async DB, models, Alembic migration matching C-5 + RLS + default-tenant seed, tenancy context, audit hash chain + verifier | Core/API | C-5 |
| B-2 | API endpoints, session JWT + dev OIDC verification, authz middleware, idempotency, problem+json, SSE (DB replay + Redis) | Core/API | B-1, C-2 |
| V-1 | Vault service (envelope crypto, tokens, reveal audit, forward, shred) | Vault/Fetcher/Providers | C-5 |
| V-2 | Fetcher service with SSRF defenses + fixture mode | Vault/Fetcher/Providers | C-1 |
| V-3 | Provider protocols, mocks, real adapters, mockserver with signed webhooks | Vault/Fetcher/Providers | C-1 |
| A-1 | LLM providers (offline, Anthropic), intake agent, injection scan, integration ranking | Agents/Worker | P-1 types |
| A-2 | DBOS onboarding workflow wiring fetch, intake, policy, providers, vault, payments; case events | Agents/Worker | B-1, V-1..3, A-1 |
| F-1 | Next.js app: J1 merchant chat (start → draft → confirm → checks progress via SSE → payment link → live), WCAG 2.2 AA basics, generated API types | Frontend | C-2 |
| PL-1 | docker-compose (postgres, redis, mockserver, vault, fetcher, api, worker, web), Dockerfiles (non-root, slim, pinned base), Makefile (`dev`, `test`, `lint`, `e2e`, `load`, `sbom`) | Platform | C-1 |
| PL-2 | GitHub Actions: PR gates (lint, types, unit, Spectral, gitleaks, OSV-Scanner, Semgrep, Trivy, license), integration tests with service containers, compose E2E + k6 smoke on `main`/`sandbox`, image build + SBOM + cosign on push, Fly deploy job gated on secrets, Dependabot | Platform | PL-1 |
| PL-3 | `infra/fly/` app configs (api/vault always-on min 1, worker/fetcher auto-stop) + `infra/README` with the $20 budget table | Platform | none |
| Q-1 | Playwright J1 journey + page objects; k6 smoke (100 sessions, p95 < 500 ms on sync endpoints); Schemathesis contract run | QA | F-1, B-2, A-2 |

Critical path: C → B-1 → B-2 / A-2 → Q-1. Policy, vault/fetcher/providers, frontend and platform run in parallel.
