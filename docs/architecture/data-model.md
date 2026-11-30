# Data model (M0–M1)

Contract C-5. The reference DDL is [`packages/contracts/db/schema.sql`](../../packages/contracts/db/schema.sql).
Alembic migrations in `packages/core` (core DB) and `services/vault` (vault DB) must produce exactly that schema.
If a migration has to differ, add a note to `docs/plan/coordination.md` and update the DDL in the same PR.

Related ADRs: 0001 (trust model), 0002 (pinning), 0005 (durable workflows), 0006 (data stores and vault),
0012 (audit), 0016 (multi-tenancy). ADR-0014 (retention, DSAR) is still **Proposed**, so retention periods aren't
set here. Nothing in M1 deletes business records except expired idempotency keys.

## Two databases, two trust zones

| | Core DB `onboardkit` | Vault DB `onboardkit_vault` |
|---|---|---|
| Who connects | `api`, `worker` (role `onboardkit_app`); platform ops (`onboardkit_platform`) | `vault` only (`onboardkit_vault_app`) |
| Holds | Tenants, cases, transcript, events, checks, decisions, payments, idempotency, audit | Wrapped keys, encrypted PII, reveal audit |
| Personal data | **None in structured columns.** Only `tok_` tokens and pseudonymous ids. Exception: the free-text transcript (see below) | All of it, encrypted |
| Hosting (sandbox/prod) | Neon project A | Neon project B (separate credentials, ADR-0006) |

There are no cross-database foreign keys. `merchants.id` (`mrc_…`) is also the vault `subject_id`, and that's the
only link between the two.

## Tenancy and RLS (ADR-0016)

- Every tenant-scoped table has `tenant_id text NOT NULL` and `ENABLE` + `FORCE ROW LEVEL SECURITY`, plus a policy
  `tenant_id = current_setting('app.tenant_id', true)`. The `true` (missing_ok) means an unset context returns
  NULL and **matches no rows**, so a forgotten context fails closed instead of erroring or leaking.
- The authz middleware (api) and each workflow step (worker) run
  `SELECT set_config('app.tenant_id', :tenant_id, true)` at the start of every transaction. The value always comes
  from a verified token or from the case row the workflow owns, never from client input.
- Children reference parents through composite `(tenant_id, id)` foreign keys, so a row can't point at another
  tenant's parent even through a bug in the app layer.
- `tenants` itself has a self-only policy (`id = app.tenant_id`). Creating and listing tenants uses
  `onboardkit_platform` (BYPASSRLS). Platform-admin writes and admin reads are written to `platform_audit_log`
  (`tenant.created`, `tenants.listed`).
- Webhooks arrive with no tenant context. `resolve_vendor_ref(provider, ref)` is a `SECURITY DEFINER` function
  owned by the platform role. It maps a vendor reference (PayPal order id, Persona inquiry id) to
  `(tenant_id, case_id)` and returns ids only. The handler then sets the context and continues as a normal
  tenant-scoped transaction. This lookup is the one platform-role use not written to `platform_audit_log`: it is
  a narrow `SECURITY DEFINER` read returning ids only, reachable only after the webhook signature is verified,
  and each verified use leaves a `webhook_receipts` row.
- DBOS system tables aren't tenant-scoped. To keep them free of PII and free text, **workflow inputs, step
  outputs and `send` payloads carry ids, codes and numbers only** (e.g. `message_id`, never message text).

## Tables (core)

| Table | Purpose | Mutability | Notes |
|---|---|---|---|
| `tenants` | Tenant registry; `ten_default` seeded | Updatable (platform role) | `status`: active, suspended, offboarded |
| `merchants` | Merchant principal = vault subject | Updatable | `email_token` is a vault token, set by the claim flow |
| `cases` | One onboarding case per merchant session | Updatable | Holds the current `profile` (ProfileDraft JSON), `profile_revision`, the pinned `bundle_hash`/`bundle_version`, `required_checks`, `event_seq`, TTFT |
| `case_messages` | Chat transcript | Insert-only (by grant) | `body` is free text. See PII notes |
| `case_events` | Ordered event log per case; SSE replay source | **Append-only** (trigger) | `(case_id, seq)` PK; `payload` = event data (non-PII) |
| `case_checks` | Latest state per required check | Updatable | `vendor_ref` is indexed for webhook resolution; `match_score` for sanctions |
| `decisions` | Policy engine (later analyst) decisions | **Append-only** (trigger) | `inputs` + `inputs_sha256` for exact replay; `supersedes_id` chains re-evaluations |
| `payment_artifacts` | Sandbox test orders | Updatable | `(provider, order_id)` unique |
| `webhook_receipts` | Verified vendor webhooks | Insert + `signalled_at` update | `(provider, vendor_event_id)` PK is the de-duplication key; stores the body hash only |
| `idempotency_keys` | Idempotency-Key store, 24 h | Updatable; purged after `expires_at` | Never stores bearer tokens |
| `audit_log` | Per-tenant hash chain | **Append-only** (trigger) | See below |
| `audit_chain_heads` | Current head per tenant chain | Updatable | Locked `FOR UPDATE` on append |
| `platform_audit_log`, `platform_audit_chain_head` | Platform chain for platform-admin actions | **Append-only** / head | Platform role only |

### Case lifecycle

`intake → awaiting_confirmation → verifying → awaiting_payment → live`, with `in_review` (T3 and every
fail-closed path), `declined` (legal-prohibition declines only, ADR-0001 D6) and `waitlisted` (unsupported country
or segment). The worker owns transitions after `intake`. The api only creates cases and records claims.

### Confirmation and pinning (ADR-0002)

The workflow's confirm step writes `profile_confirmed_revision`, `profile_confirmed_at`, `bundle_hash`,
`bundle_version` and `required_checks` **in one transaction**. CHECK constraints enforce that these are set
together. Every later `decide()` for the case uses the pinned bundle. Re-evaluating against a newer bundle writes a
new `decisions` row with `supersedes_id` and an audit entry.

### Case events and SSE

- Allocating `seq`: `UPDATE cases SET event_seq = event_seq + 1 WHERE id = :case_id RETURNING event_seq`, then
  `INSERT INTO case_events` in the same transaction. After commit, publish
  `{"case_id": …, "seq": …}` to Redis channel `case:{case_id}`.
- SSE replay: `SELECT … FROM case_events WHERE case_id = :id AND seq > :cursor ORDER BY seq`, then follow Redis.
  The event cursor is the decimal `seq`, and clients treat it as opaque.
- `payload` matches the CloudEvent `data` schema in `packages/contracts/events/` for the seven CloudEvent types.
  SSE-only types (`agent.message`, `check.started`, `check.action_required`, `integration.recommended`,
  `payment.link_created`, `case.waitlisted`) store ids and codes only. For example, `agent.message` stores
  `message_id`, and the api hydrates `text` from `case_messages` when streaming to the case's own session.

### Idempotency

Scope is `(tenant_id, principal, method, route, key)`. The flow is:
1. Insert an `in_progress` row with `request_sha256`, inside the request transaction.
2. On conflict:
   - completed + same hash → replay the stored status, headers and body with `Idempotent-Replayed: true`.
   - different hash → 422 `idempotency_key_reused`.
   - in_progress → 409 `idempotency_request_in_progress`.

`POST /v1/sessions` is anonymous (`principal = 'anonymous'`). Its stored body omits `session_token`, and a replay
mints a fresh token for the same case. This keeps bearer credentials out of the database.

## Audit hash chain (ADR-0012)

For each tenant chain (and the platform chain):

```
entry      = JSON object of all audit columns except prev_hash and hash
             (timestamps as RFC 3339 UTC strings, bytea as lowercase hex)
canonical  = RFC 8785 JSON Canonicalization Scheme (JCS) of entry, UTF-8
hash       = SHA-256( prev_hash_bytes || canonical )
prev_hash  = previous row's hash; 32 zero bytes for seq = 1
```

- To append: `SELECT seq, hash FROM audit_chain_heads WHERE tenant_id = :t FOR UPDATE`, insert `seq + 1`, then
  update the head, all in one transaction. The head is created with the tenant (seq 0, zero hash).
- The verifier recomputes every hash in `seq` order and checks the head. The daily job (GitHub Actions cron,
  ADR-0012) anchors each chain head externally. The anchor table and storage are out of scope for M1.
- In M1, at least these actions are audited: `case.created`, `profile.confirmed` (with `bundle_hash`),
  `check.completed`, `decision.created`, `payment.completed`, `case.live`, and on the platform chain
  `tenant.created`.
- `details` holds ids and codes only.

The vault's `reveal_audit` uses the same algorithm, with `reveal_audit_heads`.

## Vault (ADR-0006, ADR-0016)

```
KEK  (DEV_KEK_B64 locally; KMS adapter interface later)
 └─ tenant key        tenant_keys.wrapped_key        (one active version per tenant)
     └─ subject key   subject_keys.wrapped_key       (one per merchant subject)
         └─ secret    secrets.ciphertext             AES-256-GCM, 96-bit random nonce,
                                                     AAD = "<token>|<tenant_id>|<subject_id>|<field>"
```

- **Tokenize** creates a `secrets` row and returns `tok_…`. A subject key is created on first use.
- **Reveal** and **forward** check the purpose allowlist and the caller (the internal JWT `sub`), then decrypt in
  memory. They write a `reveal_audit` row whether allowed or denied, and never log plaintext.
- **Crypto-shred subject:** set `subject_keys.wrapped_key = NULL`, `status = 'shredded'`. All of that subject's
  ciphertexts become undecryptable, and reveal returns 410. **Shred tenant** does the same at the tenant-key level.
  Legal hold (AML retention) blocks shredding. It arrives with ADR-0014 (M4).
- Vault tables are RLS-protected too. The vault sets `app.tenant_id` from the `tenant_id` of each authenticated
  internal request.

## PII classification (M1)

| Location | Classification | Handling |
|---|---|---|
| `secrets.ciphertext` | Direct PII (email, legal name, DOB, tax id, address) | Vault only, encrypted, audited reveal |
| `merchants.email_token`, any `*_token` | Token (pseudonymous) | Safe to store in core; never log values next to free text |
| `cases.profile` | Business facts: business name, description, industry, segment, country, channels, URL, expected volume | Not logged; a sole proprietor's business name may be their personal name, so it's treated as **confidential** and excluded from events, logs and telemetry |
| `case_messages.body` | Free text that may contain incidental PII | Not logged, not placed in events, workflow inputs or telemetry; sent to an LLM only fenced and size-capped. Retention is pending ADR-0014 |
| `case_events.payload`, `audit_log.details`, CloudEvents `data` | Ids, codes, numbers | No PII by contract (schemas use `additionalProperties: false`) |
| `decisions.inputs` | Confirmed categorical facts, check statuses, signals, scores | Must not include business name, description or message text |
| `webhook_receipts` | Vendor ids and body hash | Raw body never stored |

## M2 additions (migration 0002_review_appeals)

| Table | Purpose | Mutability | PII / free text |
|---|---|---|---|
| `policy_bundles` | Canonical JSON of every pinned bundle, keyed by `(tenant_id, bundle_hash)` | **Append-only** | None |
| `case_signals` | Signals with their source; website injections keep URL + capped excerpt (J3) | **Append-only** | `excerpt` is untrusted website text: confidential, never logged/evented, fenced for LLMs |
| `appeals` | Appeal opened by an automated decline (one per decision) | **Append-only** | None |
| `appeal_statements` | Merchant appeal statements | **Append-only** | `body` is free text, handled like `case_messages.body` |
| `review_queue` | Open/closed human work items (`review`, `appeal`), SLA `due_at`, assignee | Updatable projection | Categorical facts only |
| `review_assignments` | Assignment history | **Append-only** | Staff `sub` ids only |
| `review_summaries` | Advisory reviewer summaries with citations (P1) | **Append-only** | LLM text about business facts: confidential |
| `analyst_decisions` | Links a work item to its `decisions` row; reason code, note, four-eyes stages | **Append-only** | `note` is analyst free text: never logged/evented |

Analyst decisions are ordinary `decisions` rows (`decided_by_kind = 'analyst'`). `cases.status = 'declined'` now
also follows an analyst decline. Staff identity is the IdP `sub`; CHECKs exclude `@` so emails can't be stored.
New id prefixes: `rvw_`, `asg_`, `adc_`, `apl_`, `aps_`, `sig_`, `rsm_`.

## Changes from the brief's table list

The brief named tenants, cases, case_events, decisions, audit_log and idempotency_keys (core), plus tenant_keys,
subject_keys and secrets (vault). This contract adds the following. Each one is needed by an interface the brief
already defines:
- `merchants` (the `mrc_` id and vault subject)
- `case_messages` (the transcript, which keeps free text out of events and workflow inputs)
- `case_checks` (check progress for `GET /v1/cases/{id}` and webhook resolution)
- `payment_artifacts` and `webhook_receipts` (verified, idempotent webhooks)
- `audit_chain_heads` and the platform chain tables (ADR-0012/0016)
- `reveal_audit` and `reveal_audit_heads` (audited reveal)

New id prefixes: `msg_`, `dec_`, `pay_`.
