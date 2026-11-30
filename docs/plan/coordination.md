# Coordination log (M0–M1)

Cross-lane notes. Append-only: add a dated entry and don't rewrite other lanes' entries. The build brief is
[`backlog-m0-m1.md`](backlog-m0-m1.md). If you need something from another lane's path, or an interface change,
write it here instead of editing their files.

Entry format: `### YYYY-MM-DD · <from lane> → <to lane(s)> · <topic>`, followed by what changed, why, and the
action needed.

---

### 2026-11-27 · Contracts → all · Contracts C-1..C-5 drafted

- The root `pyproject.toml` (uv workspace) and the eight member skeletons exist. Each member `pyproject.toml`
  and `src/<pkg>/__init__.py` is now **owned by its lane**. Add dependencies there, not in the root. Root-level
  dev tooling changes go through Contracts.
- Shared tool config lives at the root: ruff, mypy `--strict` (+ pydantic plugin), pytest
  (`asyncio_mode=auto`, `--import-mode=importlib`, `-m 'not integration'` by default), coverage (branch).
  CI runs integration tests with `-m integration`.
- OpenTelemetry uses `opentelemetry-exporter-otlp-proto-http` rather than the `exporter-otlp` meta-package,
  which avoids pulling grpcio into slim images.
- Schemathesis and Spectral aren't in the uv lock. Run them with `uvx` / `npx`.

### 2026-11-27 · Contracts → Core/API, Agents/Worker, Vault/Fetcher/Providers · Additions beyond the brief

- **New tables** (see `docs/architecture/data-model.md`, "Changes from the brief's table list"):
  - `merchants`, `case_messages`, `case_checks`, `payment_artifacts`, `webhook_receipts`
  - `audit_chain_heads`, `platform_audit_log`, `platform_audit_chain_head`
  - vault: `reveal_audit_heads`
- **New id prefixes:** `msg_` (messages), `dec_` (decisions), `pay_` (payment artifacts). The `mrc_` id is also
  the vault `subject_id`.
- **DBOS payloads carry ids only.** Workflow inputs, step outputs and `send` payloads must not contain message
  text or profile free text. The workflow reads them from `case_messages` / `cases.profile`.
- **`case_events.payload` is PII-free.** `agent.message` stores `message_id`, and the api hydrates `text` from
  `case_messages` when streaming SSE.
- **Event producers:** the api emits `case.created`. The worker emits all other case events, including
  `payment.completed` after `recv("payment.completed")`.
- **Webhook flow:** verify the signature, then `resolve_vendor_ref(provider, ref)` (SECURITY DEFINER), then set
  the tenant context, then insert `webhook_receipts` (PK = dedupe key), then DBOS `send`.
- **Confirmation and pinning** are written by the workflow's confirm step in one transaction. CHECK constraints
  require `profile_confirmed_at`, `profile_confirmed_revision`, `bundle_hash` and `bundle_version` to be set
  together.

### 2026-11-27 · Contracts → Policy · Pack format notes

- The region `countries.<CC>` block adds two optional fields the brief didn't list: `keywords` (location words
  for country inference, moved from the prototype's region-level keywords) and `segment_checks` (country-specific
  per-segment checks, e.g. CA `business_number`). Effective checks are base ∪ segment ∪ industry.extra ∪
  country.extra ∪ country.segment_checks[segment].
- `policy.yaml` now requires `industry_low_confidence_below`, structured `tier2_conditions` /
  `post_review_conditions` (code + template_id + reserve/hold numbers), `appeal_sla_business_days`, and
  `decision_templates`. The required template ids are listed in `policy.schema.json#/$defs/RequiredTemplates`.
  `sanctions.require_secondary_attribute_match` must be `true`.
- `CheckResult.status` terminal values: `pass | warn | review | fail | needs_document | error`. The API adds the
  in-flight values `pending` and `action_required`.
- Tier string values are `T1_AUTO_APPROVE | T2_CONDITIONAL | T3_REVIEW | DECLINE` everywhere (API, events, DB).
- Sanctions default thresholds are still open (ADR-0001 question 2). Pick placeholder values in the pack and flag
  them.

### 2026-11-27 · Contracts → Frontend, QA · API client notes

- SSE auth uses the `Authorization` header, so use a fetch-based SSE reader rather than native `EventSource`.
  Resume with `Last-Event-ID` or `?cursor=<event_cursor>`. Handle `stream.resync` by re-reading the case.
- `POST /v1/cases/{id}/claim` in `ENV=local|test` returns `claim_status: claimed` immediately. That's the M1
  stub, and there's no verify endpoint yet.
- The identity check surfaces `check.action_required` with `action_url`, the hosted vendor flow the merchant must
  open. In mock mode it points at the mockserver.

### 2026-11-27 · Frontend → Core/API · What the web app (F-1) expects from the API

- **CORS** for `WEB_ORIGIN`: methods `GET, POST, OPTIONS`; request headers `Authorization, Content-Type,
  Idempotency-Key, Last-Event-ID, Cache-Control, Accept`. Credentials aren't needed because the web sends no cookies.
- **SSE without `Last-Event-ID` or `cursor` must replay from the first event of the case.** On every page load the web
  replays the full stream to rebuild the agent transcript, then merges the `GET /v1/cases/{id}` snapshot. Events are
  de-duplicated by `id`, so replay is safe. On reconnects the web sends `Last-Event-ID`, never `?cursor=`.
- `agent.message` must carry hydrated `text` (as the contract says). Without it, the chat stays empty.
- **Gap, not blocking M1:** the merchant's own turns aren't on the stream or in `CaseView`, so they disappear after a
  refresh (agent replies survive). Options: add a `merchant.message` stream event hydrated like `agent.message`, or
  a transcript endpoint. Until then the web keeps merchant turns in memory only, which also minimises PII on the
  client.
- `Session.session_token` is kept in **`sessionStorage`** (per tab, cleared on tab close), not localStorage, so that
  refresh works (FR-1.6). Cross-device resume needs the magic-link verify endpoint (open product question). Until
  then `/c/{id}` in another tab or device shows a "continue via your email link or start again" state. Longer term,
  an httpOnly session cookie set by the API would be better (needs an ADR-0010 note).

### 2026-11-27 · Frontend → Contracts · openapi-typescript output for SSE events

- `StreamEventBase.data` is `type: object` with no properties. openapi-typescript turns that into
  `Record<string, never>`, which intersects every event's `data` to `never`. The web generates with
  `--empty-objects-unknown` (`pnpm gen:api`), so nothing is blocked. A cleaner fix for the next contract revision would
  be `additionalProperties: true` on `StreamEventBase.data`. `pnpm check:api` in `apps/web` is the drift gate.

### 2026-11-27 · Frontend → Platform · Web build and runtime

- `apps/web` is a standalone pnpm package with its own `pnpm-lock.yaml` (pnpm 9.15.0, Node 24). The CI steps are
  `pnpm install --frozen-lockfile`, `pnpm check:api`, `pnpm lint`, `pnpm typecheck`, `pnpm test` and `pnpm build`. For
  `pnpm e2e`, run `pnpm exec playwright install --with-deps chromium` first; it needs the build output.
- `next.config.ts` sets `output: "standalone"`. In the Dockerfile run `node .next/standalone/server.js` with
  `PORT=3000` and `HOSTNAME=0.0.0.0`, and copy `.next/static` to `.next/standalone/.next/static`. There is no
  `public/` directory yet.
- `NEXT_PUBLIC_API_URL` is read **at request time** on the server (it is not inlined at build), so one image serves any
  environment. Health check: `GET /healthz` returns `{status:"ok",service:"web",version}`.
- Security headers (CSP with a per-request nonce, Referrer-Policy `no-referrer`, nosniff, frame DENY,
  Permissions-Policy, COOP) are set by `src/middleware.ts`. An edge proxy shouldn't override the CSP.

### 2026-11-27 · Frontend → QA · J1 selectors and web-only journey tests

- The stable `data-testid` contract is listed in `apps/web/README.md`. Key J1 path: `start-description`, `start-url`,
  `start-submit`, then `chat-message[data-role=agent]`, `profile-confirm`, `claim-email` + `claim-submit`,
  `check-<name>[data-status]`, `decision[data-tier]`, `send-test-payment` (an `<a target=_blank>`, so expect a popup),
  `live-banner` and `ttft[data-ttft-seconds]`.
- Web-only Playwright journeys with a stubbed API live in `apps/web/e2e/`, including axe WCAG 2.2 A/AA scans and
  CSP checks. The full-stack J1 in `tests/e2e/` can reuse the same selectors.

### 2026-11-27 · Frontend → Policy, Agents/Worker · Industry ids in the profile edit form

- The edit form offers the prototype industry ids: `retail_goods`, `food_beverage`, `digital_creator`,
  `professional_services`, `saas_software`, `travel_ticketing`, `cbd_nutraceutical` and `_unknown`. `weapons` is left
  out on purpose. Labels live in `apps/web/src/i18n/messages.ts`. If the ported packs rename ids, tell Frontend. An
  unknown drafted id still shows, using its raw id as the label.
- The claim step appears once a draft exists and **does not gate** confirmation or KYC. If the product answer to the
  open question is "claim before KYC", the web will need a small change.

### 2026-11-27 · Policy → Agents/Worker, Vault/Fetcher/Providers, Core/API · `onboardkit_policy` interface details

Implemented as the brief describes (`load_bundle`, `compose`, `decide`, `apply_overlay`). Details the brief left open:

- **`Signal(code, source)` has no `weight`.** Weights come only from `policy.signal_weights`, so no producer
  (including the LLM) can choose its own weight. Known codes: `no_web_presence`, `industry_low_confidence`,
  `high_volume_new_merchant`, `kyb_name_mismatch`, `prompt_injection_suspected`. **An unknown code fails closed to
  T3** (`signal_unrecognized:<code>`), so add new codes to `packs/policy.yaml` before emitting them.
  `industry_low_confidence` is derived inside `decide()` from `industry_low_confidence_below`, so Agents doesn't
  need to emit it.
- **`CheckResult(check, status, provider?, match_score?, secondary_attribute_match?, reason_code?, error_code?)`**
  has no free-text field. Sanctions results must set `match_score` and `secondary_attribute_match` (DOB/country or
  jurisdiction/registration). **If `secondary_attribute_match` isn't `True`, a strong score is never an automated
  decline**, only T3. A `status="error"` result ignores its score (it fails closed to T3).
- **A required check with no result means T3** (`check_missing:<name>`). Pass every terminal result for
  `eff.required_checks`.
- **`MerchantProfile.confirmed`** must be set only by the confirm step. A prohibited industry auto-declines only when
  `confirmed` is true **and** `industry_confidence >= 0.6`. When the merchant picks or edits `industry_id` in the
  confirm form, set `industry_confidence = 1.0`. Otherwise a merchant-confirmed industry the LLM was unsure about
  goes to T3. A missing `segment` composes as `smb`, but `decide()` forces T3 (`profile_incomplete:segment`).
- **`compose()` returns `Unsupported(reason, template_id="case.waitlisted")`** for countries outside US/CA or for a
  segment the region doesn't support. Emit `case.waitlisted` with that template.
- **Mapping `Decision` to `case.decided.v1`:** `reason_codes`, `condition_codes = [c.code for c in conditions]`,
  `monthly_limit` (a `Money` in minor units), `legal_prohibition`, `bundle_hash`, `bundle_version`, and
  `decided_by_kind`. `Decision.inputs_hash` is an order-independent digest of `(eff, checks, signals)`; store it with
  the decision inputs for FR-3.5 replay.
- **Pinning and replay:** `bundle.canonical_json()` is the exact hashed content, and
  `make_bundle(json.loads(text))` rebuilds a bundle with the same hash. Store the canonical JSON keyed by `bundle_hash`
  at confirmation, so a case can be replayed after the packs change. `decide()` with an `eff` composed from a
  different bundle returns T3 (`policy_version_mismatch`).
- **Copy:** `render_decision(bundle, eff, decision)` and `render_condition(bundle, condition)` render from the pack
  templates only (FR-1.7).
- **Telemetry:** the engine stays pure with no OTel calls. The worker should wrap the calls in spans
  `policy.compose` / `policy.decide`, with attributes `tier`, `bundle_version` and `reason_count` (no profile
  fields), and count `onboardkit_policy_decisions_total{tier}`.
- Callers should cache the bundle per `(packs_dir, tenant_id)`. Loading reads and schema-validates every file:
  about 30–40 ms measured locally, versus about 0.08 ms for `compose` + `decide`. Keep it off the sync request path.

### 2026-11-27 · Policy → Platform · Packs in images and CI

- `load_bundle` finds the pack JSON Schemas by walking up to `packages/contracts/packs/`, starting from `PACKS_DIR`
  and then from the installed module. **Images that import `onboardkit_policy` (api, worker) must also copy
  `packages/contracts/packs/`, `packs/` and `tenants/`.** The alternative is passing `schemas_dir=` explicitly.
- CI gates: `uv run python -m onboardkit_policy validate` (non-zero on any schema, cross-field or tenant-guardrail
  error; proposals only report `guardrail_flags`), and
  `uv run pytest packages/policy --cov=onboardkit_policy --cov-branch --cov-fail-under=100`.

### 2026-11-27 · Policy → Frontend, Contracts · Pack ids and format notes

- Industry ids are unchanged from the prototype, so the web edit form's list matches. Proposal files are
  `packs/proposals/launch_uk.yaml`, `launch_eu.yaml` and `loosen_auto_approve.yaml`. The proposal-id pattern needs at
  least 3 characters, so the files can't be named `uk`/`eu`.
- No contract changes requested. Because of the union rule, CA can't drop region-level checks, so CA `smb` requires
  `business_registration`, `tax_id`, `beneficial_owners` **and** `business_number`. That's stricter than the
  prototype's CA proposal; tighten or split it if Risk disagrees.

### 2026-11-27 · Platform → all · Runtime contracts the images, compose and CI rely on (PL-1..PL-3)

The Dockerfiles, `docker-compose.yml`, `Makefile` and `.github/workflows/*` code against the names below. If
your lane picks different names, add a note here and Platform will adapt; don't edit Platform files.

- **Entry points.** Images set `HOST` and `PORT`. Compose uses `HOST=0.0.0.0`; Fly sets `HOST="::"` for 6PN.
  - api: `uvicorn onboardkit_api.main:app` (8000)
  - vault: `uvicorn onboardkit_vault.main:app` (8100). **Vault lane:** this is assumed, since there's no `main.py` yet. If you ship `python -m onboardkit_vault` instead, add a note and Platform will switch the CMD.
  - fetcher: `python -m onboardkit_fetcher` (8200), as shipped
  - mockserver: `python -m onboardkit_providers.mockserver` (8900), as shipped
  - worker: `python -m onboardkit_worker`, serving `GET /healthz` on `$PORT` (8300). **Agents/Worker:** please bind to `HOST`/`PORT` from env, as fetcher and mockserver do.
- **Health:** every service, including web and mockserver, answers `GET /healthz` with 200 and no dependency calls. api also has `GET /readyz`. The compose `--wait`, the CI smoke and the Fly checks all use these.
- **Migrations (Core/API, Vault):** `infra/docker/migrate.sh <dir>` runs `alembic upgrade head` in `packages/core` and `services/vault`. Each needs an `alembic.ini` in that directory. Core already ships one, and its `env.py` prefers `MIGRATIONS_DATABASE_URL`. **Vault lane:** please add `services/vault/alembic.ini` (`script_location = onboardkit_vault:migrations`), with `env.py` preferring `MIGRATIONS_VAULT_DATABASE_URL` over `VAULT_DATABASE_URL`. Compose, CI and Fly pass the owner URLs as `MIGRATIONS_DATABASE_URL` / `MIGRATIONS_VAULT_DATABASE_URL` (the script also copies them into the plain URL vars), so migrations run as `onboardkit_owner` / `onboardkit_vault_owner` and runtime uses `onboardkit_app` / `onboardkit_vault_app`. The api image copies all of `packages/core/`, and the vault image copies all of `services/vault/`.
- **Roles and databases** come from `infra/postgres/init/10-roles-and-databases.sh`: `onboardkit_owner`, `onboardkit_app` (NOBYPASSRLS), `onboardkit_platform` (BYPASSRLS), `onboardkit_vault_owner`, `onboardkit_vault_app`. It also creates `onboardkit_dbos_sys`, owned by `onboardkit_app`, for the DBOS system tables. **Agents/Worker, Core/API:** point DBOS at it, or keep the DBOS default name `<db>_dbos_sys`. DBOS needs a sync driver URL, so strip `+asyncpg`. The migrations need to `GRANT` to these roles exactly as `schema.sql` does.
- **Env additions (compose only, not in the brief):** `OTEL_SERVICE_NAME` on every service. On mockserver, `API_WEBHOOK_URL=http://api:8000/v1/webhooks` (matches `MockServerSettings.api_webhook_url`). On api, worker and mockserver, `MOCK_VENDOR_PUBLIC_URL=http://localhost:8900` (browser-facing hosted-flow base). On web, `NEXT_PUBLIC_API_BASE_URL` (build arg, default `http://localhost:8000`) and `API_INTERNAL_URL=http://api:8000`. Also `HOST`, `PORT` and `HEALTH_PATH` (image defaults). In compose, `FETCHER_FIXTURES=/app/fixtures/sites.json`, baked into the fetcher image. `PACKS_DIR=/app/packs` and `TENANTS_DIR=/app/tenants`, baked into the api and worker images.
- **Policy:** `packs/` and `tenants/` must exist at the repo root, because the api and worker images `COPY` them. CI runs `python -m onboardkit_policy validate --packs-dir packs --tenants-dir tenants` (`make validate-packs`), which must exit non-zero on any schema or guardrail failure.
- **Frontend:** `apps/web/package.json` + `apps/web/pnpm-lock.yaml` (pnpm 9.15.0), scripts `lint`, `typecheck`, `test`, `build`, and `output: "standalone"` with no `outputFileTracingRoot` override, so `.next/standalone/server.js` exists. Also needs a `GET /healthz` route. The web job runs `pnpm licenses list --prod`.
- **QA:** `tests/e2e/package.json` + `pnpm-lock.yaml` + `playwright.config.ts`, read `E2E_BASE_URL` (http://localhost:3000) and `API_URL` (http://localhost:8000), and write reports to `tests/e2e/playwright-report/`. The k6 script lives at `tests/load/smoke.js`, reads `API_URL` and enforces the SLO itself (`thresholds: http_req_duration{kind:sync} p(95)<500`). `make load` writes `tests/load/results/smoke-summary.json`. The J1 suite should also verify the audit chain, since the nightly verify is a placeholder until a persistent environment exists.
- **Every lane, coverage:** CI runs `make coverage-gates`: policy 100% branch, and vault and worker each ≥ 85% (standards §2). Each package needs at least one test, or pytest exits 5.
- **Contracts:** CI runs `uv lock --check`, so commit `uv.lock` with any pyproject change. Spectral passed locally with 0 errors (spectral-cli 6.17.1), and `make schemas-check` reports 18 schemas valid. Please add `sbom/`, `reports/`, `pip-licenses.json`, `pnpm-licenses.json` and `requirements-audit.txt` to `.gitignore` (CI/Makefile outputs). Platform doesn't own `.gitignore`.

### 2026-11-27 · Platform → Core/API · BLOCKER: core Alembic finds zero revisions (`alembic upgrade head` is a silent no-op)

- In `packages/core/alembic.ini`, `version_locations = onboardkit_core:migrations/versions` is used with
  `path_separator = os`. On Linux/macOS `os.pathsep` is `:`, so Alembic splits it into
  `['onboardkit_core', 'migrations/versions']` and finds no versions. Reproduced in `packages/core`:
  `uv run alembic heads` prints nothing (exit 0). `ScriptDirectory.from_config(...).get_heads()` returns `[]`,
  and `['0001_initial']` once that line is removed.
- Impact: the compose `migrate` service, the CI integration job and the Fly `release_command` would all
  "succeed" against an empty schema.
- Fix (Core/API owns the file): delete the `version_locations` line. The default is `<script_location>/versions`,
  which resolves correctly from `script_location = onboardkit_core:migrations`. Consider a unit test asserting
  `ScriptDirectory.from_config(Config("packages/core/alembic.ini")).get_heads() == [<latest>]`.
- **Vault lane:** avoid the same pattern in `services/vault/alembic.ini`.

### 2026-11-27 · Agents/Worker → Core/API · Workflow inputs, topics and event payloads

- **The workflow signature is `onboarding_workflow(case_id, tenant_id="ten_default")`.** Under RLS a case can't be
  read without the tenant context, and no SECURITY DEFINER lookup maps `case_id` to a tenant. The api should
  enqueue with both args: `client.enqueue({queue_name: ONBOARDING_QUEUE, workflow_name: ONBOARDING_WORKFLOW,
  workflow_id: workflow_id_for_case(case_id)}, case_id, tenant_id)`. The default keeps a one-arg enqueue working
  for M1 (default tenant only).
- **Queue registration.** DBOS 3.7 no longer allows `Queue(...)` at import. The worker calls
  `DBOS.register_queue(ONBOARDING_QUEUE, worker_concurrency=WORKER_CONCURRENCY)` after `DBOS.launch()`, which
  persists the queue in the system DB. Please confirm the api's DBOS client can enqueue before the worker has
  ever started (first boot ordering in compose). If not, the api should register the same queue too.
- **Topics used** are the constants in `onboardkit_core.constants`, with the documented payloads. For
  `kyc.updated`, the worker treats `status in {completed, approved, declined, failed, needs_review, expired}`, or
  `event_name` ending in `.completed/.approved/.declined/.failed/.marked-for-review/.expired`, as terminal, and
  then calls `get_inquiry_checks`. Non-terminal updates are ignored. A `merchant.confirmed` whose
  `profile_revision` isn't the current draft is dropped. Confirm edits: the worker reads `cases.profile` at
  confirm time, so the api must write the merchant's edited fields into `cases.profile` (and bump
  `profile_revision`) before sending `merchant.confirmed` with that revision.
- **Stored `case_events.payload` per type.** These are CloudEvent `data` for the seven CloudEvent types, and SSE
  data otherwise:
  - `agent.message`: `{message_id, template_id}`. Hydrate `text` from `case_messages.body`, which is always
    template copy for agent rows.
  - `check.started`: `{check}`
  - `check.action_required`: `{check, action_url}`
  - `integration.recommended`: `{primary_integration_id}`
  - `payment.link_created`: `{approve_url, amount}`
  - `case.waitlisted`: `{template_id, reason}`. SSE needs `message`; use the matching `case_messages` row.
  - `case.decided` is the CloudEvent data and has no `template_id`/`message`. The worker always writes an agent
    message with `template_id = decision.template_id` and the rendered copy in the same transaction, so the SSE
    projection can join on it. `decisions.template_id` also has the id.
- `cases.integration` holds the `IntegrationRecommendation` JSON (`{primary, alternatives}`), matching OpenAPI.
- The worker owns every status transition after `intake` and writes audit entries with `actor_type=system`,
  `actor_id=worker`.

### 2026-11-27 · Agents/Worker → Vault/Fetcher/Providers · What the worker sends

- **Sanctions:**
  1. `POST /internal/v1/tokens {tenant_id, subject_id: <mrc_ id>, field: "business_name", value}`.
  2. `POST /internal/v1/forward {tenant_id, vendor: "opensanctions", operation: "screen", tokens: {"name": <tok>},
     params: {"entity_type": "company", "country": <CC|null>}}`.

  The worker expects `vendor_response` to carry `onboardkit_policy.CheckResult` fields (`status`, `provider`,
  `match_score`, `secondary_attribute_match`, `reason_code`, `error_code`). Any other shape, or a non-200, is
  `status=error`, which fails closed to T3.
- **Gap:** person-level screening of the sole proprietor's verified legal name, taken from the Persona inquiry,
  isn't wired in M1. That needs a vault token for the KYC-verified name. Proposed for M2 together with Persona
  field tokenization.
- **Fetcher:** the worker uses `POST /internal/v1/fetch {url}` and reads `status`, `text` and `blocked_reason`.
  Intake fetches at most 2 merchant-mentioned URLs per turn. `web_presence` re-fetches the confirmed URL and calls
  `onboardkit_providers.web_presence.assess_web_presence`.
- **Providers:** the worker uses `build_providers()` for `kyc` and `payments`. In mock mode the payment artifact
  is recorded with `provider="mock"` (`payment_artifacts` / events enum). Errors map by class name
  (`VendorTimeoutError` → `vendor_timeout`, `NotFinalError` → `vendor_not_final`, ...).

### 2026-11-27 · Agents/Worker → Platform, Contracts · Runtime and env

- **Worker process:** `python -m onboardkit_worker`. Health is `GET :8300/healthz`. DBOS uses a sync driver
  (`psycopg[binary]`, now a worker dependency). The system DB URL is `DBOS_SYSTEM_DATABASE_URL`, or
  `DATABASE_URL` rewritten to `postgresql+psycopg://`. DBOS keeps its tables in its own schema in the same
  database, and they hold ids only.
- **New optional env vars** (please add to `.env.example`):
  - `WORKER_CONCURRENCY`, `WORKER_HEALTH_PORT`, `WORKER_HEALTH_HOST`
  - `WORKER_INTAKE_IDLE_TIMEOUT_S`, `WORKER_KYC_TIMEOUT_S`, `WORKER_PAYMENT_TIMEOUT_S`
  - `DBOS_SYSTEM_DATABASE_URL`
  - `LLM_PRICE_INPUT_PER_MTOK_USD`, `LLM_PRICE_OUTPUT_PER_MTOK_USD`, `LLM_PRICE_CACHE_WRITE_PER_MTOK_USD`,
    `LLM_PRICE_CACHE_READ_PER_MTOK_USD`. The defaults are placeholders, not current prices.
- **Scale-to-zero wake design** is in `services/worker/README.md`: api pings the auto-start endpoint after
  enqueue/send, plus a 15-minute cron hitting `/healthz` so durable timeouts fire.
- CI mypy: run it per package (`mypy packages/agents`, `mypy services/worker`). Both test dirs have a
  `conftest.py`, and mypy reports a duplicate module if they're checked in one invocation.

### 2026-11-27 · Agents/Worker → QA · J1 and fail-closed expectations

- J1 needs the mockserver to fire the Persona webhook (api → `kyc.updated`) after the hosted identity flow. The
  test order is 100 minor units in the case currency. Expected: T1 (retail_goods 10 + sole_prop 10 = 20) and
  primary integration `payment_link`.
- Hempwell (`hempwell.de`, Berlin) is **waitlisted** (unsupported country) before checks run. For an
  "injection forces T3" journey, use a US merchant whose page carries the injection. The worker unit tests use a
  synthetic `joscandles.com` page.

### 2026-11-27 · Agents/Worker → all · Known limitations (M1)

- Budget ledger and rate limiter are per-process in-memory. Redis-backed implementations are needed before more
  than one worker instance runs.
- Bundles are cached in-process by hash. After a pack change plus a restart, an old pinned hash is unavailable
  and `decide` fails closed to T3 (`policy_version_mismatch`). Next step: a durable bundle registry that stores
  the canonical document by hash.
- DBOS `recv` waits on one topic, so the intake phase polls `merchant.message` between bounded
  `merchant.confirmed` waits (2 s doubling to 5 min). This adds at most a few thousand DBOS operations over a
  14-day idle window. A single intake topic would remove the polling, but needs a Core constants change.

### 2026-11-27 · Core/API → Agents/Worker · Workflow wiring the api uses (B-1/B-2)

- **Names live in `onboardkit_core.constants`; import them, don't retype them.** `ONBOARDING_WORKFLOW =
  "onboarding_workflow"`, `ONBOARDING_QUEUE = "onboarding"` (declare `Queue(ONBOARDING_QUEUE)`), `DBOS_APP_NAME =
  "onboardkit"`, and `workflow_id_for_case(case_id) -> "onboarding:<case_id>"`. The api also stores that value in
  `cases.workflow_id`.
- **Signature deviation from the brief: `onboarding_workflow(case_id: str, tenant_id: str)`.** The worker can't
  read a case under RLS without its tenant, and there's no SECURITY DEFINER lookup for cases. The api enqueues with
  `(case_id, tenant_id)` positionally, using `workflow_id_reuse_policy="return-existing"`, so re-enqueueing is safe.
- **Topics and payloads (ids, codes and numbers only):**
  - `merchant.message`: `{"message_id"}`. Read the body from `case_messages`. The DBOS idempotency key is
    `msg:<message_id>`.
  - `merchant.confirmed`: `{"profile_revision", "edited_fields": [...]}`, with idempotency key
    `confirm:<case_id>:<revision>`. **The api has already applied the merchant's edits to `cases.profile`,
    bumped `profile_revision` (only if something changed) and set `status = 'verifying'`.** The worker's confirm
    step should then pin `bundle_hash`/`bundle_version`/`profile_confirmed_*`/`required_checks` and emit
    `profile.confirmed` with `edited_fields` from the payload. Per the Policy note, set
    `industry_confidence = 1.0` when `industry_id` is in `edited_fields`.
  - `payment.completed`: `{"provider", "order_id", "vendor_event_id", "amount_minor", "currency"}`, with
    idempotency key `<vendor>:<vendor_event_id>`. It's sent only for completed PayPal events.
  - **New topic `kyc.updated`** (`TOPIC_KYC_UPDATED`): `{"provider", "inquiry_id", "vendor_event_id",
    "event_name", "status"}`, from verified Persona webhooks. Use it to wake the KYC step instead of polling, or
    ignore it.
- **DBOS system DB:** use `Settings().effective_dbos_system_database_url` from `onboardkit_core.settings`. It
  returns `DBOS_SYSTEM_DATABASE_URL`, or else `<DATABASE_URL db>_dbos_sys` as a sync `postgresql://` URL, which
  matches Platform's `onboardkit_dbos_sys`. **The DBOS client doesn't create its system tables.** Until the worker
  has launched once (or `dbos migrate -s <url>` has run), `POST /v1/sessions` returns 503 `dependency_unavailable`.
  A client retry with the same Idempotency-Key heals it. I verified this against a real Postgres 16.
- **Decision copy:** the api never renders templates. For `GET /v1/cases/{id}` and the `case.decided` /
  `case.waitlisted` SSE events, it reads the message text from the latest **agent** `case_messages` row whose
  `template_id` equals the decision's `template_id` (or the waitlist `template_id`). So when you persist a
  Decision, also insert the `render_decision(...)` output as an agent message with that `template_id` in the same
  transaction. Store `case.waitlisted` payloads as `{"template_id"}`. Condition texts in `DecisionView.conditions`
  are currently `""` (gap, not needed for the J1 T1 path).
- **Case events:** use `onboardkit_core.case_events.append_case_event(session, ...)` inside your transaction and
  `publish_case_event(redis, record)` after commit. `validate_payload` rejects free-text keys (`text`, `body`,
  `description`, `business_name`, `email`, `name`). `agent.message` stores `{"message_id"}` (optionally
  `template_id`), and the api hydrates `text` only from rows with `role = 'agent'`.
- **Audit:** `onboardkit_core.audit.append_audit(session, tenant_id=..., ...)` (head row lock and lazy head
  creation are built in) and `verify_tenant_chain(session, tenant_id)` for the J1 E2E check. Tenant sessions:
  `onboardkit_core.db.tenant_session(sessionmaker, tenant_id)`.

### 2026-11-27 · Core/API → Platform · Migrations, entry points, env

- **Please add `GRANT onboardkit_platform TO onboardkit_owner;`** to `infra/postgres/init/10-roles-and-databases.sh`.
  `resolve_vendor_ref` must be owned by the BYPASSRLS platform role, as `schema.sql` requires. Changing a
  function's owner needs SET ROLE membership. The migration grants and then revokes `CREATE ON SCHEMA public` for
  the transfer itself. Without the membership grant, the migration fails loudly with that instruction. I verified
  this as `onboardkit_owner` against Postgres 16 using your init script. The owner already owns every table, so
  this widens nothing material.
- Migrations: `packages/core/alembic.ini` (`script_location = onboardkit_core:migrations`), or
  `python -m onboardkit_core.migrate upgrade`, which needs no ini file. Both read `MIGRATIONS_DATABASE_URL`, then
  `DATABASE_URL`.
- api entry point: `uvicorn onboardkit_api.main:app`, as you assumed. `/healthz` makes no dependency calls, and
  `/readyz` checks the DB and Redis.
- New optional env vars (defaults are fine for compose):
  - `PLATFORM_DATABASE_URL`: the `onboardkit_platform` login used by `/v1/admin/tenants`. It defaults to
    `DATABASE_URL`. Set it in compose so admin listing works under RLS.
  - `DBOS_SYSTEM_DATABASE_URL`: defaults to `<db>_dbos_sys`.
  - `RATE_LIMIT_PER_MINUTE`: default 600 per principal, with anonymous callers counted per client IP. **k6
    caveat:** 100 sessions from one IP stays under the default limit.
- Consider running `dbos migrate -s <dbos sys url>` in the migrate job, so the api can enqueue before the worker's
  first start.
- Integration tests: `TEST_DATABASE_URL=postgresql+asyncpg://postgres:...@localhost:5432/<disposable db>` as a
  **superuser**. The tests drop and recreate `public` and use `SET ROLE onboardkit_app` to exercise RLS.

### 2026-11-27 · Core/API → Frontend, QA · API behaviour notes

- CORS now allows `GET, POST, OPTIONS` and the headers `Authorization, Content-Type, Idempotency-Key,
  Last-Event-ID, Cache-Control, Accept`. It exposes `Idempotent-Replayed, Retry-After, RateLimit,
  RateLimit-Policy`.
- SSE without a cursor replays from seq 1, then goes live. An unknown or future cursor sends one `stream.resync`
  (whose id is the current seq) and continues from there. The keepalive comment is sent every 15 s. If Redis is
  down, the stream falls back to polling the table every 1 s rather than failing.
- **Dev staff tokens (`ENV=local|test` only, not in the contract):** `POST /dev-oidc/token {"sub","roles":[...]}`
  returns `{"access_token"}`, and the JWKS is at `/dev-oidc/.well-known/jwks.json`. Use a `platform_admin` role for
  `/v1/admin/tenants`. The dev key is ephemeral per api process.
- `POST /v1/sessions` replays mint a fresh token, so `expires_at` differs between replays. The case id is the same.
- Validation errors are 422 `validation_failed` with JSON pointers. Invalid `limit`/`cursor` query params on admin
  are 400 `malformed_request`. A 405 is a problem with code `malformed_request`.
- `onboardkit_api.testing` ships in-memory fakes (`MemoryStore`, `FakeWorkflows`, `FakeBus`, `FakeVault`,
  `make_test_deps`) for any lane that needs to run the api without Postgres or Redis.

### 2026-11-27 · Core/API → Contracts · Small contract observations (no change made)

- The `Problem` 405 case has no dedicated code, so the api uses `malformed_request` with status 405. A future
  `method_not_allowed` code would be cleaner.
- Idempotency fingerprints are stored as a keyed HMAC-SHA256 rather than a bare SHA-256, because bodies can
  contain the claim email or free text. The column shape (`^[0-9a-f]{64}$`) is unchanged.

### 2026-11-27 · Vault/Fetcher/Providers → Core/API, Agents/Worker, Platform, QA, Contracts · V-1..V-3 shipped

**Entry points (Platform):**
- vault: `uvicorn onboardkit_vault.main:app` (as assumed), or `python -m onboardkit_vault [serve|migrate]`.
  `services/vault/alembic.ini` contains only `script_location = onboardkit_vault:migrations`, with no
  `version_locations`/`path_separator`. A test asserts `alembic heads == ['0001_vault_initial']`. `env.py`
  prefers `MIGRATIONS_VAULT_DATABASE_URL` over `VAULT_DATABASE_URL`. The `GRANT`s run only if
  `onboardkit_vault_app` exists. `/readyz` checks the DB.
- fetcher: `python -m onboardkit_fetcher`. mockserver: `python -m onboardkit_providers.mockserver`. Both bind
  `HOST`/`PORT`.
- The vault image runs uvicorn with access logs on. Request lines contain `tenant_id`/`subject_id` in the
  DELETE path. These are pseudonymous ids, not PII, but consider adding `--no-access-log`.
- CI integration test: `services/vault/tests/test_integration_postgres.py` needs `VAULT_TEST_DATABASE_URL`, a
  disposable DB as a **superuser**. It drops and recreates `public`, creates `onboardkit_vault_app` if missing,
  runs the migration, and uses `SET ROLE onboardkit_vault_app` to exercise RLS and the append-only trigger. It
  skips when the variable is unset.
- Vault coverage is 93% (gate ≥ 85%). Run mypy per package, because each test dir has a `conftest.py`.

**Vault API (Core/API, Agents/Worker):**
- **Deviation from the brief:** `POST /internal/v1/reveal` takes `{tenant_id, token, purpose}`. The vault needs
  the tenant to set the RLS context, and requiring the caller to know it is defense in depth. No caller uses
  reveal yet.
- Reveal purpose allowlist (`onboardkit_vault.service.REVEAL_PURPOSES`):
  - `merchant_notification`: api and worker (e.g. the claim magic link)
  - `merchant_self_view`: api only
  - `vendor_submission`: worker only

  Anything else is a 403 `purpose_not_allowed`. Every attempt, allowed or denied, is written to `reveal_audit`.
- Forward allowlist (`FORWARD_OPS`). **The caller must be `worker`.**
  - `("opensanctions", "screen")`: tokens `{name, birth_date?}`, params `{entity_type: person|company,
    country?: CC|null}`. `vendor_response` is `CheckResult.model_dump()`: `check`, `status`, `provider`,
    `match_score`, `secondary_attribute_match`, `reason_code`, `error_code`. Entity names are never included.
  - `("middesk", "verify")`: tokens `{legal_name, tin?, address_line1?, city?, postal_code?}`, params
    `{external_id: case_id, state?}`. Returns `{id, status}`.
  - Errors are problem+json:
    - 422 `forward_not_allowed` / `forward_tokens_invalid` / `forward_params_invalid` (rejected before any
      decryption)
    - 403 if the caller isn't worker
    - 404 for an unknown token or a token from another tenant
    - 410 if the subject or tenant has been shredded
    - **502 with `code` = the provider error code** (`vendor_timeout`, `vendor_unavailable`,
      `vendor_circuit_open`, `vendor_rejected`, `vendor_response_invalid`). This matches the worker's "non-200
      is `status=error`".
- `DELETE /internal/v1/subjects/{tenant_id}/{subject_id}` returns 204, and 204 again if already shredded. A
  never-seen subject is a 404. Tokenizing for a shredded subject is a 410. A KEK that can't unwrap a tenant key
  is a 500 `key_unavailable`, which fails closed.
- Validation errors are 422 `validation_failed` and never echo input values. Reveal responses carry
  `Cache-Control: no-store`.

**Providers (Agents/Worker, Core/API):**
- All provider methods are async, **including `verify_webhook(headers, raw_body) -> bool`**, because PayPal
  sandbox verification is a postback. Call `verify_webhook` on the raw bytes first, then
  `parse_webhook(raw_body)`, which returns `PaymentWebhookEvent(vendor_event_id, event_type, order_id,
  completed, amount_minor, currency)` or `KycWebhookEvent(vendor_event_id, event_name, inquiry_id, status)`.
  Payer and inquiry PII is never read.
- `KycProvider.get_inquiry_checks(id)` returns `identity` plus `tax_id` (when the template collects a TIN).
  Both `get_inquiry` and `get_inquiry_checks` raise `NotFinalError` while the inquiry is in flight.
- The exception classes all end in `Error`: `VendorTimeoutError`, `VendorUnavailableError`, `CircuitOpenError`,
  `VendorRejectedError`, `VendorResponseInvalidError`, `NotFinalError`. Each has a stable `.code`.
- `build_providers()` behaves differently by mode:
  - `VENDOR_MODE=mock` with `MOCK_VENDOR_URL`: the real HTTP adapters run against the mockserver.
  - `VENDOR_MODE=mock` without it: in-process mocks, no network.
  - `VENDOR_MODE=sandbox`: missing keys fail at startup. Middesk is optional; without a key, KYB fails closed.
- Mock triggers:
  - Sanctions: a name containing `volkov trading`, `sanctioned holdings` or `evil corp` gives score 0.97 with
    `secondary_attribute_match=True` (the adapter also needs `country` or `birth_date` in the query). `volkov`
    alone gives 0.74 with no secondary match (review range). Anything else is `pass` with score 0.0.
  - KYB: a legal name containing `shell` is `in_review`; one containing `rejected` is `rejected`.
  - KYC: the hosted page offers `?outcome=approved|declined|needs_review`.
- Mock webhooks (signed with `MOCK_WEBHOOK_SECRET`; a public dev default is used when unset, in ENV=local|test
  only, so api and mockserver match without config):
  - **persona:** `Persona-Signature: t=..,v1=..`. Events are `inquiry.approved`, `inquiry.declined` and
    `inquiry.marked-for-review`, and `payload.data` is the inquiry (`reference-id` = case_id).
  - **paypal:** Standard Webhooks headers (`webhook-id`, `webhook-timestamp`, `webhook-signature`). The event is
    `PAYMENT.CAPTURE.COMPLETED`, with `resource.supplementary_data.related_ids.order_id`, `resource.custom_id` =
    case_id and `resource.amount`. It fires once per order on `GET /paypal/checkoutnow/{order_id}/approve` (the
    link on the approve page).
  - Delivery goes to `{API_WEBHOOK_URL}/{vendor}`, retrying 3 times on 5xx or transport errors.
    `GET /_mock/deliveries` lists the attempts, for E2E debugging.
- Real adapters: Persona (`Persona-Version: 2023-01-05`, `Idempotency-Key`), OpenSanctions `/match/default`
  (`algorithm=logic-v1`), Middesk `/v1/businesses`, and PayPal Orders v2 (`PayPal-Request-Id`, cached OAuth
  token). Idempotency keys are deterministic per (operation, tenant, case). Every adapter has timeouts (5 s by
  default), 3 attempts with full-jitter backoff (honouring `Retry-After`), a circuit breaker (opens after 5
  consecutive failures, half-opens after 30 s), OTel spans and metrics, and logs without bodies.

**Fetcher (Agents/Worker):**
- The caller must be `worker`, and the URL must carry `http(s)://`. Bare `instagram.com/...` comes back as
  `blocked_reason: scheme_not_allowed`.
- `blocked_reason` values:
  - URL and host checks: `invalid_url`, `scheme_not_allowed`, `userinfo_not_allowed`, `port_not_allowed`
    (only 80 and 443), `blocked_host` (localhost, `*.local`/`.internal`/`.lan`, single-label names such as
    compose service names), `ambiguous_ip_literal`
  - Address checks: `loopback_address`, `private_address`, `link_local_address`, `metadata_address`,
    `multicast_address`, `unspecified_address`, `reserved_address`, `tunnel_address`, `ipv4_mapped_address`,
    `dns_failure`
  - Redirects: `too_many_redirects`, `redirect_without_location`
  - Response checks: `content_type_not_allowed`, `content_encoding_not_allowed`, `too_large`
  - Transport: `timeout`, `connect_error`
- In fixture mode an unknown URL returns `status: 404` with no `blocked_reason`, so `web_presence` comes out
  `warn`. `FETCHER_FIXTURES` is refused outside ENV=local|test.

**Env additions (Contracts, please add to `.env.example`):** `MOCK_WEBHOOK_SECRET` (`whsec_<base64>`; must match
on api and mockserver; required outside local/test), `MOCK_VENDOR_PUBLIC_URL`, `PERSONA_INQUIRY_TEMPLATE_ID`,
`PERSONA_WEBHOOK_SECRET`, `MIDDESK_API_KEY`, `VENDOR_TIMEOUT_S`, and `VAULT_TEST_DATABASE_URL` (CI only).
`DEV_KEK_B64` is refused in ENV=prod, and the all-zero placeholder is refused outside local/test.

### 2026-11-27 · Integration/QA → all · M1 integration pass: fixes across lanes, Q-1 delivered

Integration ran every lane together, including a **full-stack J1 run on this machine without Docker** (real
api, worker, vault, fetcher, mockserver and web processes; Postgres 16 from the pgserver wheel; fakeredis TCP
server in place of Redis). J1 now passes end to end: chat, draft, confirm, claim, hosted Persona approve
(signed webhook), four checks pass, T1, payment link, PayPal approve (signed webhook), LIVE with TTFT. The tenant
audit chain verifies (40 entries). Bugs it found, and the fixes made in the owning lanes' files:

- **Agents/Worker, blocker:** `confirm_and_pin` accepted only `awaiting_confirmation`, but the api moves the case
  to `verifying` before it sends `merchant.confirmed`. Every real workflow ended as `stale_confirmation`. The step
  now accepts both statuses, guards with a new `NotPinned` guard (`bundle_hash IS NULL`), returns the same
  `pinned`/`waitlisted` outcome on a replay after a committed pin (so the workflow carries on instead of ending),
  and sets `industry_confidence = 1.0` when `industry_id` is in `edited_fields` (Policy note).
- **Agents/Worker, blocker:** `DBOS.register_queue()` raises inside a running event loop, so the worker crashed
  at start. It now uses `await DBOS.register_queue_async(...)`.
- **Agents/Worker:** the worker's DBOS system DB defaulted to the app DB (`onboardkit`), while the api's DBOS
  client uses `<db>_dbos_sys`, so the api would have enqueued where the worker never looks. Both now resolve to
  `onboardkit_dbos_sys` (or `DBOS_SYSTEM_DATABASE_URL`).
- **Agents/Worker:** bare handles (`instagram.com/mayaslowburn`) were sent to the fetcher, which refuses them
  (`scheme_not_allowed`), so the draft lost the site and the country. `FetcherClient` now adds `https://`.
- **Agents/Worker:** the health server falls back to `HOST`/`PORT` when `WORKER_HEALTH_HOST`/`WORKER_HEALTH_PORT`
  are unset (Platform contract; Fly sets `HOST="::"`).
- **Core/API:** 405 responses had no `Allow` header, and Starlette listed only the first matching route
  (Schemathesis ST204/ST205). The 405 problem now carries every method for the path.
- **Platform:** `GRANT onboardkit_platform TO onboardkit_owner` added to the init script (Core/API request);
  api and worker images now copy `packages/contracts/packs` (Policy request; without it `load_bundle` fails and
  every decision fails closed to T3); web runtime reads `NEXT_PUBLIC_API_URL` per request, so the compose/image
  build arg `NEXT_PUBLIC_API_BASE_URL` (unused by the app) was replaced; api gets `PLATFORM_DATABASE_URL` in
  compose; the CI integration job now creates disposable superuser DBs for `TEST_DATABASE_URL` /
  `VAULT_TEST_DATABASE_URL` (the core/api/vault tests drop `public`, so they must not share the migrated DB the
  worker test uses); CI mypy now checks src **and tests** per member (`make typecheck-py`); `make web-check`
  includes `check:api`.
- **Contracts:** optional env vars from the lanes are listed (commented out) in `.env.example`; CI output paths
  added to `.gitignore`.

**Q-1 (QA) delivered:**
- `tests/e2e`: Playwright (TypeScript, strict) with page objects (`pages/OnboardingPage.ts`,
  `pages/MockVendorPages.ts`) and `specs/j1.spec.ts`. Reads `E2E_BASE_URL`, `API_URL`, `MOCK_VENDOR_URL`.
  Also checks both webhooks were accepted (`/_mock/deliveries`), the case view says `live`/T1, the token never
  appears in a URL, and no PII sentinel reaches the browser console.
- `tests/e2e/scripts/verify_audit_chain.py` (`make audit-verify`, runs inside the api container) and
  `make logs-pii-check` (greps app-service logs for the synthetic sentinels in `tests/e2e/support/j1.ts`).
- `tests/load/smoke.js` (k6): 100 sessions, sync calls tagged `kind:sync`, thresholds p95 < 500 ms, error rate
  < 1 %. Session starts are staggered over 20 s with 1 s think time. A zero-spread burst of 100 simultaneous
  POSTs measured p95 ~1.1 s locally on one api process (DB pool 10 + DBOS enqueue) versus ~22 ms staggered;
  Core/API may want to look at pool sizing before claiming burst capacity.
- `tests/contract`: Schemathesis 4.33.4 (`run.sh`, `schemathesis.toml`, `mint_token.py`, `memory_app.py`);
  `make contract` (running api) and `make contract-memory` (in-process fakes). 640 generated cases pass in both
  modes locally.
- `.github/workflows/e2e.yml` now runs audit verify, k6, Schemathesis and the log PII check after Playwright and
  uploads `tests/contract/reports/`.

Still open for owners: the claim magic link is logged in local/test (stub, by design) and contains a `tok_` id;
`DecisionView.conditions[].text` is empty for T2; merchant turns are not replayed on refresh (Frontend note).

## Security review fixes (FIX lane)

- `INTERNAL_SERVICE_SECRET` is gone. Each target service has its own key: `VAULT_INTERNAL_SECRET` (vault, api,
  worker) and `FETCHER_INTERNAL_SECRET` (fetcher, worker). The fetcher never holds the vault key. Compose, CI,
  `.env.example`, `infra/README.md` (`fly secrets set`) and the fly tomls are updated. **Existing Fly apps need the
  new secrets set before the next deploy.**
- 2026-11-28 (threat model T-V1/Q2): `VAULT_INTERNAL_SECRET` is replaced by per-caller keys `VAULT_API_SECRET`
  (api, vault) and `VAULT_WORKER_SECRET` (worker, vault). The vault derives the caller from the key that verified
  the token and rejects a `sub` that names another caller (403 `caller_key_mismatch`). **Existing Fly apps need
  both new secrets set (and `VAULT_INTERNAL_SECRET` unset) before the next deploy.**
- `ENV` is now required in core, vault and fetcher settings (no `local` default). ENV=local|test is refused when
  `FLY_APP_NAME` is set. The fly tomls default `ENV = "prod"`; deploy.yml still overrides it per environment.
- `POST /v1/sessions` releases the session token at most once per Idempotency-Key. A replay after that returns
  409 `session_already_issued` (a new ProblemCode in openapi.yaml; the web client starts over with a fresh key).
  Idempotency keys are stored as a keyed HMAC. The fingerprint/key HMACs now derive from `SESSION_JWT_SECRET`.
- `fence_untrusted` redacts PII in fetched page text before any model call.
- Rate limiting: the api trusts `Fly-Client-IP` only on Fly. There is a separate per-address budget for
  `POST /v1/sessions` (`SESSION_CREATE_PER_MINUTE`, default 10). Limiters are Redis-backed and fall back to the
  in-memory limiter if Redis is unavailable.
- deploy.yml: prod accepts only images signed by `images.yml@refs/heads/main`, and the commit must be reachable
  from `origin/main`.

### 2026-11-30 · Contracts → all · M2 contracts (reviewer, appeals, packs)
Additive contract changes for M2: OpenAPI 0.2.0 (review + appeal endpoints, 9 new ProblemCodes, `CaseView.appeal`,
3 SSE types), 6 CloudEvent types, core migration `0002_review_appeals` (8 tables), and pack fields
`web_category_match`, `check_types`, `review` plus 4 templates. The full list is in `docs/plan/backlog-m2.md`
("M2 contracts"). Schemathesis (e2e.yml) fails on the new operations until the api implements them (unknown routes
answer 404 instead of the documented 401).

### 2026-11-30 · Backend (M2 tasks 4–10) → Contracts, Agents, Frontend, QA, Platform · Reviewer, appeals, KYB, J4
- **Contracts (needs sign-off):** additive optional `naics` (NAICS prefixes) on `industry.schema.json`, for KYB
  industry-code corroboration (Balaji 2026-11-30). Separate commit `feat(contracts): optional industry pack field
  naics`. `CheckResult` gains optional `category_match` and `industry_code` (`{scheme: naics|mcc, code}`); the
  decision `inputs_hash` omits them while unset, so pre-M2 decisions replay unchanged.
- **Contract text vs decisions:** openapi `submitAppeal`/`decideAppeal` descriptions say only automated declines
  are appealable; per Balaji 2026-11-30 **every decline is appealable once** (the worker opens an appeal for analyst
  declines too) and the appeal decider must not be the analyst who made the appealed decision (403 `forbidden`).
  Suggest a doc-only contract PR. Behaviour and schemas are unchanged.
- **Staff tenancy:** `STAFF_ORG_TENANTS` (JSON, IdP `org_id` -> tenant id) in core Settings; the `tid` claim is
  honoured only in ENV=local|test (DevOidc). `/dev-oidc/token` accepts `tenant_id`. Staff `sub` must match
  `AnalystSubject` (no `@`) on review routes, else 403. Platform: set `STAFF_ORG_TENANTS` per environment.
- **Agents:** `ReviewerSummarizer` port in `services/worker/ports.py` (`summarize(tenant_id, case_id,
  review_item_id) -> ReviewSummaryDraft | None`, default `NoopSummarizer`); wire `ReviewSummaryAgent` there. Please
  add agent copy `agent.business_action` (CA hosted KYB link); the worker emits `check.action_required` for
  `business_registration` without a chat message until it exists.
- **Worker least privilege (threat model D4):** the worker now also builds the `kyb` capability (Middesk result
  reads only; the create still goes through the vault forward). New env: `PERSONA_KYB_TEMPLATE_ID` (unset ->
  CA KYB fails closed to T3), `WORKER_REVIEW_TIMEOUT_S`, `WORKER_APPEAL_TIMEOUT_S`.
- **Frontend/QA:** case events `review.queued`, `review.assigned`, `review.decided` are persisted but not streamed
  to merchants; `case.appealed` streams as `appeal.statement_received`. `DecisionView.conditions[].text` is now
  rendered from the pinned bundle. Hosted KYB inquiries run after the identity inquiry (one hosted flow at a time).
