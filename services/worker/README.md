# onboardkit-worker

DBOS Transact worker (ADR-0005) running one durable `onboarding_workflow` per case. Health: `GET :8300/healthz`.
Run: `python -m onboardkit_worker` (or the `onboardkit-worker` script).

## Workflow

`onboarding_workflow(case_id, tenant_id="ten_default")`. The tenant is an input because, under RLS, a case can't be
read without the tenant context and nothing resolves `case_id` to a tenant. The api passes it from the verified
session. Workflow id: `onboardkit_core.constants.workflow_id_for_case(case_id)`.

| # | Step (DBOS step name) | What it does | Timeout / retries |
|---|---|---|---|
| 1 | `intake` | Reads the merchant transcript, fetches up to 2 mentioned URLs through the fetcher, fences them, scans for injection, then drafts with `IntakeAgent` (offline or Anthropic, with fallback) | 90 s, 2 attempts |
| 2 | (same transaction) | Writes the draft revision and emits `profile.drafted` + `agent.message` + an audit entry with the LLM trace metadata | |
| 3 | `recv(merchant.confirmed)` | Waits for the merchant to confirm the current revision (new messages trigger a fresh draft) | idle timeout 14 d |
| 4 | `confirm_and_pin` | Runs `compose` on the confirmed profile, pins `bundle_hash`/`bundle_version` and the required checks; `Unsupported` leads to `waitlisted` | 15 s |
| 5 | `kyc_start` → `recv(kyc.updated)` → `kyc_collect` | Hosted Persona inquiry (identity + tax_id), emits `check.action_required` | vendor 65 s; KYC wait 24 h |
| 5 | `check.sanctions` | Tokenizes the business name in the vault, then `vault.forward(opensanctions, screen)` | 65 s |
| 5 | `check.web_presence` | Fetches the confirmed URL through the fetcher, then `assess_web_presence` | 65 s |
| 5 | `check.<other>` | No executor in M1, so `needs_document` (policy sends it to T3) | 15 s |
| 6 | `decide` | `decide()` against the **pinned** bundle, then writes the Decision + `case.decided` + decision copy (pack template) + audit | 15 s |
| 7 | `recommend_and_order` → `recv(payment.completed)` → `mark_live` | Ranks integrations, creates the sandbox test order (1.00), waits for the verified webhook, then sets LIVE and records TTFT | payment wait 7 d |
| 8 | T3 | Status `in_review`; the analyst flow is M2 | |

**Fail closed.** A vendor error or timeout becomes a check with `status=error`, which the policy turns into T3. A
policy or engine exception becomes a T3 decision with `policy_error`. Any unhandled step failure becomes T3 with
`workflow_error` (`fail_closed`). Nothing in the worker can approve or decline on its own.

**Idempotency.** Every state change is one guarded transaction (`CaseStore.apply(Mutation)`): status/revision
guards, "check not terminal", "no decision with these inputs" and "no open payment". DBOS re-executes a step whose
checkpoint was lost, and that run finds its guard already consumed, so it writes nothing. External calls are
naturally idempotent or keyed: the inquiry is reused from `case_checks.vendor_ref` and the order from
`payment_artifacts`.

**No PII in DBOS.** Workflow inputs, step outputs and `send` payloads are ids, codes and numbers. Message text is
read from `case_messages` inside steps; page text never leaves the intake step.

**Topics.** These are `onboardkit_core.constants`: `merchant.message`, `merchant.confirmed`, `kyc.updated`,
`payment.completed`. DBOS `recv` waits on one topic at a time. After the first draft, the workflow alternates a
bounded wait on `merchant.confirmed` with a non-blocking check of `merchant.message`. The bound backs off from 2 s
to 5 min and resets on activity.

## Scale-to-zero wake design (ADR-0005, ADR-0007)

- The worker machine auto-stops when idle. All waits (`recv` timeouts, KYC and payment windows) are durable rows in
  the DBOS system tables, so a stopped worker loses nothing.
- **Wake on work:** the api, after enqueueing or `send`ing, makes a private request to the worker's auto-start
  endpoint (Fly: any request to the internal address starts a stopped machine). On start, `DBOS.launch()`
  recovers every pending workflow, and queued workflows are dequeued.
- **Wake on time:** a scheduled job (GitHub Actions cron or a Fly scheduled machine) hits `:8300/healthz` every 15
  minutes. That starts the worker, which resumes any wait whose deadline has passed. Timeouts therefore fire within
  about 15 minutes of when they are due. That is fine for the 24 h KYC window, the 7 d payment window and the
  future nudges.
- The deploy wiring (auto-start endpoint, cron) is the Platform lane's (PL-2/PL-3). This service only needs
  `DBOS.launch()` at boot and a cheap `/healthz`.

## Configuration

Shared: `onboardkit_core.settings` (`DATABASE_URL`, `REDIS_URL`, `VAULT_URL`, `FETCHER_URL`,
`VAULT_INTERNAL_SECRET`, `FETCHER_INTERNAL_SECRET`, `VENDOR_MODE`, ...). Agents: `LLM_PROVIDER`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`.
Worker-only, all optional:

| Var | Default | Meaning |
|---|---|---|
| `PACKS_DIR` / `TENANTS_DIR` | `packs` / `tenants` | Policy bundle sources |
| `DBOS_SYSTEM_DATABASE_URL` | `DATABASE_URL` with the `+psycopg` driver | DBOS system tables (own schema) |
| `WORKER_HEALTH_PORT` / `WORKER_HEALTH_HOST` | `8300` / `0.0.0.0` | Health server |
| `WORKER_CONCURRENCY` | `20` | DBOS queue `worker_concurrency` |
| `WORKER_INTAKE_IDLE_TIMEOUT_S` | `1209600` (14 d) | Abandon intake after this much silence |
| `WORKER_KYC_TIMEOUT_S` | `86400` | Wait for the hosted identity flow |
| `WORKER_PAYMENT_TIMEOUT_S` | `604800` | Wait for the first payment |
| `LLM_PRICE_*_PER_MTOK_USD` | placeholders | Cost accounting for traces and budgets |

## Tests

`uv run pytest services/worker` runs the workflow logic over in-memory fakes. It uses the real policy bundle and
engine, the real provider mocks and the offline LLM, with no Postgres. `tests/test_sql_store_integration.py` is
`@pytest.mark.integration` (CI, migrated Postgres).
