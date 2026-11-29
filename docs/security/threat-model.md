# OnboardKit threat model

- **Status:** Draft — for review with Balaji · **Date:** 2026-11-28 · **Scope:** as built through M1 (sandbox branch)
- **Method:** STRIDE per entry point, plus the OWASP Top 10 for LLM Applications 2025 (`LLM01`–`LLM10`,
  https://genai.owasp.org/llm-top-10/) and the OWASP Top 10 for Agentic Applications 2026 (`ASI01`–`ASI10`,
  https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/).
  Target: OWASP ASVS Level 2 (standards §3).
- **Related:** PRD §8–9; ADR-0001, 0003, 0006, 0010, 0016 (Accepted, M0–M1); ADR-0014 and ADR-0015 (**Proposed, not built**);
  `docs/architecture/data-model.md`; `docs/plan/coordination.md`.
- **Conventions:** `path:line` references are to the tree on 2026-11-28. Residual risk is Low / Med / High after the
  current mitigation. "Planned" is never "built". No deployment exists yet (`deploy.yml` skips without `FLY_API_TOKEN`),
  so the runtime facts below come from `docker-compose.yml` and `infra/fly/*.toml`.

---

## 1. Scope and system summary

| Container | Role | Reachability | Holds |
|---|---|---|---|
| `web` (Next.js) | Merchant UI | Public | No secrets; session token in `sessionStorage` (coordination.md, Frontend F-1) |
| `api` (FastAPI) | Sessions, cases, SSE, webhook ingress, admin | Public (the only public Fly app, `infra/fly/api.toml:30`) | `SESSION_JWT_SECRET`, `VAULT_API_SECRET`, Persona webhook secret, PayPal client + webhook id, core DB (app + platform roles), Redis |
| `worker` (DBOS) | Durable workflow, intake agent, vendor calls, policy decide | Private (Flycast) | `VAULT_WORKER_SECRET`, `FETCHER_INTERNAL_SECRET`, LLM key, core DB, Persona API key, PayPal client |
| `vault` | Tokenize, reveal, detokenize-and-forward, crypto-shred | Private | Vault DB, KEK (`DEV_KEK_B64`), `VAULT_API_SECRET` + `VAULT_WORKER_SECRET`, sanctions/KYB vendor keys |
| `fetcher` | Fetch merchant URLs, HTML to text | Private; internet egress | `FETCHER_INTERNAL_SECRET` only (`services/fetcher/src/onboardkit_fetcher/settings.py:1-6`) |
| `mockserver` | Vendor emulator, signs mock webhooks | Local/CI only | `MOCK_WEBHOOK_SECRET` |
| Postgres core (`onboardkit`, `onboardkit_dbos_sys`) | Cases, transcript, events, decisions, audit, DBOS state | Private | Tokens, business facts, free-text transcript |
| Postgres vault (`onboardkit_vault`) | Wrapped keys, ciphertext, reveal audit | Vault only (`infra/postgres/init/10-roles-and-databases.sh:58-63`) | Encrypted direct PII |
| Redis | SSE fan-out, rate-limit counters | Private | Ids and counters only |

External processors: LLM provider (Anthropic; `LLM_PROVIDER=offline` by default, `docker-compose.yml:225`), Persona
(hosted KYC), OpenSanctions (screening), PayPal sandbox (test payment), Middesk (KYB; optional, fails closed without a
key, `packages/providers/src/onboardkit_providers/factory.py:146-154`).

```mermaid
flowchart LR
  subgraph TB0["Internet - untrusted"]
    MB["Merchant browser"]
    SB["Staff browser"]
    VW["Vendor webhook senders"]
    SITES["Arbitrary merchant URLs"]
  end
  subgraph TB1["Public edge - TB1"]
    WEB["web"]
    API["api"]
  end
  subgraph TB2["Private network: Fly 6PN / compose backend - TB2"]
    WRK["worker + intake agent"]
    FET["fetcher"]
    RDS[("Redis")]
    CORE[("Postgres core + DBOS sys")]
    VLT["vault"]
  end
  subgraph TB3["Vault data zone - TB3"]
    VDB[("Postgres vault DB")]
  end
  subgraph TB4["External processors - TB4"]
    LLM["LLM provider"]
    PER["Persona"]
    OSN["OpenSanctions"]
    MID["Middesk"]
    PPL["PayPal sandbox"]
  end
  MB -->|"HTTPS"| WEB
  MB -->|"REST + SSE, session JWT"| API
  SB -->|"staff OIDC JWT"| API
  VW -->|"signed webhooks"| API
  API -->|"SQL, RLS; DBOS enqueue/send ids only"| CORE
  WRK -->|"SQL, RLS; DBOS recv"| CORE
  API --- RDS
  WRK --- RDS
  API -->|"tokenize, HS256 aud=vault"| VLT
  WRK -->|"tokenize / forward, HS256 aud=vault"| VLT
  VLT -->|"SQL, RLS"| VDB
  VLT -->|"detokenize-and-forward"| OSN
  VLT -->|"detokenize-and-forward"| MID
  WRK -->|"HS256 aud=fetcher"| FET
  FET ==>|"GET, SSRF boundary"| SITES
  WRK -->|"redacted + fenced prompt"| LLM
  WRK -->|"create inquiry, get checks"| PER
  WRK -->|"create order"| PPL
  API -->|"webhook verify postback, sandbox"| PPL
```

Trust boundaries: **TB1** internet to `web`/`api`; **TB2** `api` to `worker` only through DBOS tables (no direct RPC);
**TB2 to TB3** only the vault process holds vault DB credentials and the KEK; **fetcher egress** is the SSRF and
untrusted-content boundary; **TB4** vendors and the LLM are separate processors (PII to vendors only via vault forward or
vendor-hosted flows; nothing raw to the LLM by design).

## 2. Assets

| ID | Asset | Where | Impact if lost |
|---|---|---|---|
| A1 | Direct merchant PII (email, legal name, tax id, DOB, address) | `secrets.ciphertext`, vault DB; AES-256-GCM | Regulatory breach, identity fraud |
| A2 | Key hierarchy: KEK → tenant key → subject key | KEK in vault env; wrapped keys in `tenant_keys`/`subject_keys` (`services/vault/src/onboardkit_vault/crypto.py:1-10`) | Total loss of A1 confidentiality, or of availability if destroyed |
| A3 | Confidential business facts + free-text transcript | `cases.profile`, `case_messages.body`, `decisions.inputs` (core DB) | Sole-proprietor names are personal data (data-model.md "PII classification") |
| A4 | Audit chains | `audit_log`, `platform_audit_log` (core); `reveal_audit` (vault) | Loss of non-repudiation and replay evidence |
| A5 | Policy bundles | `packs/`, `tenants/` in Git and images; pinned `bundle_hash` per case | Wrong tiers, limits or checks for every merchant |
| A6 | Decisions and case state | `decisions` (append-only), `cases.status` | Fraudulent approval, wrongful decline |
| A7 | Internal service secrets | `VAULT_API_SECRET`, `VAULT_WORKER_SECRET`, `FETCHER_INTERNAL_SECRET`, `SESSION_JWT_SECRET`, DB passwords | Impersonation of services or merchants |
| A8 | Webhook secrets and vendor keys | `PERSONA_WEBHOOK_SECRET`, `PAYPAL_WEBHOOK_ID`, `MOCK_WEBHOOK_SECRET`, vendor API keys, LLM key | Forged KYC/payment events; vendor and LLM spend |

## 3. Attack surfaces

| # | Entry point | Who can reach it | AuthN / AuthZ | Existing controls |
|---|---|---|---|---|
| S1 | `POST /v1/sessions` | Anyone on the internet | Anonymous; tenant = `ten_default` (`services/api/src/onboardkit_api/middleware.py:131-134`) | Per-IP budget 10/min (`middleware.py:104-105`); token released once per Idempotency-Key (`routes/sessions.py:75-85`); 64 KiB body cap (`http_utils.py:18`) |
| S2 | `GET /v1/cases/{id}`, `POST …/messages`, `…/confirm`, `…/claim` | Holder of a session JWT | HS256 session JWT, 24 h (`packages/core/src/onboardkit_core/auth.py:122-152`, `constants.py:50`); `cid` must equal path id, else 404 (`authz.py:87-92`); handler re-checks `merchant_id` (`routes/cases.py:34-40`); RLS tenant from token | Deny-by-default route table, app refuses to start if a route lacks a policy (`authz.py:33-48`, `app.py:152-160`); per-principal 600/min (`middleware.py:96-103`); Idempotency-Key with keyed HMAC fingerprints (coordination.md, Security review fixes) |
| S3 | `GET /v1/cases/{id}/events` (SSE) | Session JWT holder | As S2; ownership checked before the 200 (`routes/events.py:23-25`) | Payloads PII-free; `text` hydrated only from `role='agent'` rows (coordination.md, Core/API B-1/B-2); `Cache-Control: no-store` |
| S4 | `GET/POST /v1/admin/tenants` | Staff with IdP token | RS256/ES256 via JWKS, `iss`+`aud` required (`auth.py:218-232`); `platform_admin` role (`authz.py:93-98`) | BYPASSRLS `onboardkit_platform` connection; create audited to platform chain (`routes/admin.py:92-104`); limit ≤ 100 |
| S5 | `/healthz`, `/readyz`; `/dev-oidc/*` | Anyone; dev-oidc only in `ENV=local|test` | Public | DevOidc refused outside dev (`app.py:169-170`); dev ENV refused on Fly (`packages/core/src/onboardkit_core/settings.py:97-99`); ports bound to 127.0.0.1 locally (`docker-compose.yml:205-206`) |
| S6 | `POST /v1/webhooks/persona` | Anyone (vendor IP not allowlisted) | HMAC-SHA256 `Persona-Signature`, 5-min window (`packages/providers/src/onboardkit_providers/signing.py:95-116`) | Verify raw bytes before parse (`routes/webhooks.py:44-54`); 256 KiB cap; dedupe PK `(provider, vendor_event_id)`; body hash only stored (`schema.sql:233-244`) |
| S7 | `POST /v1/webhooks/paypal` | Anyone | Sandbox: PayPal verify-webhook-signature postback + 5-min window (`paypal.py:139-176`); mock: Standard Webhooks HMAC (`signing.py:65-86`) | As S6; unknown vendor → 404 (`routes/webhooks.py:37-40`); webhook routes are rate-limit exempt (`middleware.py:39`) |
| S8 | vault `POST /internal/v1/tokens` | `api`, `worker` on TB2 | HS256 `aud=vault`, `sub∈{api,worker}`, lifetime ≤ 300 s (`services/vault/src/onboardkit_vault/auth.py:22-45`, `app.py:40`) | Strict bodies, id regexes, value ≤ 4096 chars (`models.py:10-26`); 422 never echoes values (`app.py:87-89`); OpenAPI/docs disabled (`app.py:82-84`) |
| S9 | vault `POST /internal/v1/reveal` | `api`, `worker` | As S8 + purpose allowlist per caller (`service.py:33-37`) | Every attempt audited in the deciding transaction (`service.py:206-234`); `no-store`; **no caller uses reveal in M1** |
| S10 | vault `POST /internal/v1/forward` | `worker` only | As S8 + `FORWARD_CALLERS={"worker"}` (`service.py:38`) | Op allowlist `FORWARD_OPS` (`service.py:80-102`); field-source and single-subject checks (§5); params `extra=forbid`; vendor call after commit (`service.py:292`) |
| S11 | vault `DELETE /internal/v1/subjects/{tenant}/{subject}` | `api` only | As S8 + `SHRED_CALLERS={"api"}` (`service.py:41`) | Path regexes (`app.py:188-196`); audited; idempotent 204. **No api route calls it in M1** (DSAR not built) |
| S12 | fetcher `POST /internal/v1/fetch` | `worker` only | HS256 `aud=fetcher`, `sub=worker` (`services/fetcher/src/onboardkit_fetcher/app.py:27,72-77`) | SSRF guard (T-F*); URL and text never logged (`app.py:90-99`) |
| S13 | LLM prompt inputs | Merchant text (S2) and fetched page text (S12) | n/a (data path) | Redact → clean → cap → escape → fence (`packages/agents/src/onboardkit_agents/untrusted.py:161-211`); single output tool; schema-validated (§4.6) |
| S14 | DB roles, RLS, `resolve_vendor_ref` | `api`/`worker` (`onboardkit_app`), admin (`onboardkit_platform`), vault (`onboardkit_vault_app`) | Role passwords; `NOBYPASSRLS` app roles (`10-roles-and-databases.sh:41-45`) | ENABLE+FORCE RLS on all tenant tables, missing context matches no rows (`schema.sql:341-385`; vault `migrations/versions/0001_vault_initial.py:103-121`); append-only triggers (`schema.sql:147,207,305,330`; vault `0001_vault_initial.py:92`); SECURITY DEFINER function with pinned `search_path` (`schema.sql:249-258`) |
| S15 | CI/CD and supply chain | Contributors, GitHub Actions, registries | Branch protection + CODEOWNERS (`.github/CODEOWNERS`); `permissions: {}` default (`ci.yml:12`) | SHA-pinned actions; gitleaks, OSV, Semgrep, CodeQL, Trivy, Checkov, license gate (`ci.yml:216-411`); cosign keyless sign + SBOM + provenance (`images.yml:137-157`); deploy verifies signer identity and main ancestry (`deploy.yml:98-131`) |

**Security cost on the synchronous path** (standards §8 budget; estimates, not measured except where noted):

| Control | Cost per request | Budget line |
|---|---|---|
| Session JWT HS256 verify (local) | < 1 ms | auth 20 ms |
| Staff JWT verify (JWKS cached 300 s, `auth.py:215`) | < 1 ms warm; one 3 s-capped fetch on key refresh | auth 20 ms |
| Rate limit: Redis `INCR` (+`EXPIRE` on first hit) (`ratelimit.py:102-118`) | 1 RTT, ~1–3 ms | cache 10 ms |
| RLS `set_config` per transaction + idempotency row | 1–2 extra statements | DB 80 ms |
| Measured: `POST /v1/sessions` p95 ~22 ms staggered, ~1.1 s on a 100-request burst (coordination.md, Q-1) | | burst exceeds 500 ms; pool sizing open |
| Webhook PayPal verify postback (sandbox): up to 3 attempts × 5 s (`resilience.py:16`) | seconds | outside the merchant SLO (vendor-facing), but see T-W4 |

## 4. Threats

### 4.1 Public API (S1–S5)

| ID | STRIDE | Threat | Current mitigation | Residual | Planned |
|---|---|---|---|---|---|
| T-A1 | S | Forged or replayed merchant session token | HS256 with ≥ 32-byte secret that must differ from the other keys and from dev defaults (`settings.py:108-130`); `iss`/`aud`/`exp`/`jti` required (`auth.py:124-145`) | Low | — |
| T-A2 | S | Stolen session token (XSS, shared device) reused for 24 h; no revocation list | `sessionStorage` not `localStorage`; CSP with nonce in `web` (coordination.md, Frontend F-1); token never in URLs (Q-1 E2E check) | Med | Magic-link claim + shorter TTL / refresh; httpOnly cookie needs an ADR-0010 note (coordination.md) |
| T-A3 | E/I | IDOR: access another merchant's case | `cid` == path id → 404 (`authz.py:90-91`); `merchant_id` re-check (`routes/cases.py:38`); RLS by `tid` | Low | Generated endpoint × role × ownership × tenant matrix (ADR-0010) is partial: only merchant + platform_admin routes exist |
| T-A4 | E | Cross-tenant access via a crafted `tid` | `tid` comes only from a token we signed; RLS FORCE on every tenant table | Low | Tenant from host/IdP org (not wired; all sessions are `ten_default`) |
| T-A5 | D | Session-creation flood (rows + a DBOS workflow + LLM budget per session) | 10/min per IP, Redis-backed with in-memory fallback (`middleware.py:104-105`, `ratelimit.py:106-111`); `Fly-Client-IP` trusted only on Fly (`ratelimit.py:124-152`) | Med | WAF / Cloudflare in front of `api` (infra/README.md gap table); per-principal quotas once identity exists |
| T-A6 | D | SSE connection exhaustion (long-lived streams are one "request" each) | Rate limit counts connects; 15 s keepalive; Redis-down falls back to 1 s polling (coordination.md) | Med | Per-principal concurrent-stream cap; Fly concurrency limits (`api.toml:37`) |
| T-A7 | T | Mass assignment / profile tampering on confirm | Explicit DTO patch; only listed fields; worker re-intersects `allowed_edits` (`services/worker/src/onboardkit_worker/steps.py:406-419`) | Low | — |
| T-A8 | I | Error and validation leakage | RFC 9457 problems, no stack traces (`app.py:97-133`); validation errors exclude input (`http_utils.py:61-69`); OpenAPI not served (`app.py:184`) | Low | — |
| T-A9 | E | Admin abuse: `platform_admin` from any IdP token with that role claim; no step-up | Asymmetric JWKS verify; role check; `tenant.created` audited | Med | Step-up auth and MFA enforcement at IdP (ADR-0010); audit `list_tenants` reads (see §6 D3) |
| T-A10 | R | Merchant denies an action | Audit entries for `case.created`, `profile.confirm_requested`, claim (`routes/sessions.py:52-54`, `routes/cases.py:126-136,179-188`) on a hash chain | Low | External chain anchoring (ADR-0012; nightly verify is a placeholder, `nightly.yml:22`) |

### 4.2 Vendor webhooks (S6–S7)

| ID | STRIDE | Threat | Current mitigation | Residual | Planned |
|---|---|---|---|---|---|
| T-W1 | S/T | Forged KYC or payment event to push a case to LIVE | Signature verified over raw bytes before parsing (`routes/webhooks.py:44-54`); constant-time compare (`signing.py:84,114`) | Low | — |
| T-W2 | R/T | Replay of a captured webhook | 5-min window (`signing.py:21`, `paypal.py:155`); dedupe PK; DBOS idempotency key `<vendor>:<event_id>` (`routes/webhooks.py:100`) | Low | — |
| T-W3 | S | A ref recorded by the mock provider resolved by a real vendor's webhook | `'mock'` refs trusted only when `providers.mode == "mock"` (`services/api/src/onboardkit_api/webhooks.py:46,77,107`); `VENDOR_MODE=mock` refused in prod (`providers/settings.py:41-42`); dev mock secret only in local/test (`settings.py:45-50`) | Low | — |
| T-W4 | D | Forged PayPal-shaped requests make `api` call PayPal's verify endpoint (amplification); repeated vendor failures can open the breaker (5 failures, 30 s) and 503 legitimate webhooks | **2026-11-28:** per-address webhook budget checked before verification (`WEBHOOK_RATE_LIMIT_PER_MINUTE`, default 120/min, `middleware.py`; 429 with `Retry-After`, vendors retry); PayPal retries delivery; 503 carries `Retry-After` | Low–Med (a distributed flood still reaches the postback) | Cheap pre-checks (cert URL host allowlist) before the postback; Cloudflare WAF rule |
| T-W5 | T | Payment for a different amount or currency marks the case LIVE | `mark_live` refuses an amount/currency mismatch, and since 2026-11-28 a completion with no amount or currency (§5, G9) | Low | — |
| T-W6 | I | Webhook body (payer/inquiry PII) persisted or logged | Only SHA-256 stored; parsers read ids/amounts only (`paypal.py:182-208`); body never logged (`routes/webhooks.py:3-6`) | Low | — |

### 4.3 Vault (S8–S11), the main data boundary

| ID | STRIDE | Threat | Current mitigation | Residual | Planned |
|---|---|---|---|---|---|
| T-V1 | S/E | Caller impersonation between `api` and `worker` at the vault | **2026-11-28:** per-caller keys: api holds only `VAULT_API_SECRET`, worker only `VAULT_WORKER_SECRET`; the vault derives the caller from the key that verified the token and rejects a `sub` naming another caller (403 `caller_key_mismatch`, `services/vault/src/onboardkit_vault/auth.py`). Fetcher holds no vault key; tokens ≤ 300 s; private network only | Low (the vault itself holds both keys) | Asymmetric workload tokens; app-level mTLS at the vault boundary (ADR-0003, not built) |
| T-V2 | I | Exfiltrate a token's plaintext by forwarding it in a vendor field it was not stored for (e.g. `tax_id` as sanctions `name`) | Field-source check (§5) | Low | — |
| T-V3 | I | Mix two merchants' values in one vendor call | Single-subject check (§5) | Low | Bind forward to the case's subject (vault does not know `case_id`; `KybParams.external_id` is unverified, `service.py:61-63`) |
| T-V4 | T | Mislabelled tokenize (caller stores arbitrary text as `business_name`) | Field names are caller-chosen (`models.py:14`); AAD binds field so relabelling later fails (`crypto.py:94-96`) | Low | Field-name allowlist per caller |
| T-V5 | I | Ciphertext or wrapped key copied across rows/tenants | AES-GCM AAD binds token, tenant, subject, field and key version (`crypto.py:86-96`); RLS + explicit tenant predicate (`db.py:246-261`) | Low | — |
| T-V6 | I | KEK compromise: KEK is an env var in process memory; no KMS adapter yet | Vault refuses to start in `ENV=prod` and refuses the all-zero KEK outside local/test (`services/vault/src/onboardkit_vault/settings.py:36-44`); only vault holds it | **High** for sandbox once deployed | KMS adapter (ADR-0006); `KmsAdapter` protocol exists (`crypto.py:28-37`) |
| T-V7 | D | Irreversible shred by the wrong caller | `SHRED_CALLERS={"api"}` (§5); audited; no route exposes it | Low | DSAR flow with staff step-up and legal hold (ADR-0014, Proposed) |
| T-V8 | R | Deny a reveal/forward happened | Every attempt (allowed or denied) appended to a per-tenant hash chain in the same transaction (`db.py:264-312`); UPDATE/DELETE blocked by trigger and grants (`0001_vault_initial.py:92,126-131`) | Low | External anchoring |
| T-V9 | I | Tenant/subject ids in vault access logs | Pseudonymous ids only; values never logged (`app.py:107-131`) | Low | `--no-access-log` (coordination.md, V-1..V-3) |

### 4.4 Fetcher (S12), the SSRF and untrusted-content boundary

| ID | STRIDE | Threat | Current mitigation | Residual | Planned |
|---|---|---|---|---|---|
| T-F1 | I/E | SSRF to metadata, loopback, private, 6PN (`fdaa::/16` is ULA), Docker service names | Scheme/port/userinfo checks, single-label and `.internal`/`.local` hosts blocked, numeric-host tricks rejected (`netguard.py:95-134`); every resolved IP classified incl. mapped/6to4/Teredo/NAT64 (`netguard.py:64-92`) | Low | Platform egress firewall (no per-app egress on Fly; infra/README.md gap table) |
| T-F2 | T | DNS rebinding between check and connect | Resolve once, block if any answer is non-public, connect to the pinned IP with Host + SNI (`netguard.py:143-167`, `fetch.py:146-161`) | Low | — |
| T-F3 | E | Redirect to an internal address | Manual redirects, each hop re-validated and re-pinned, max 3 (`fetch.py:143-184`) | Low | — |
| T-F4 | D | Huge, slow or compressed responses | 1 MiB cap, 20 000-char text cap, 8 s total / 3 s connect, identity encoding only, text/html and text/plain only (`settings.py:27-32`, `fetch.py:190-209`) | Low | — |
| T-F5 | E | Compromised fetcher pivots to vault/core | No DB, no vault key (`settings.py:1-6`); `trust_env=False`, cookies cleared (`fetch.py:140,150`); compose hardening (`docker-compose.yml:8-16`) | Low–Med (still on the shared 6PN/backend network) | Separate network segment when the platform allows |
| T-F6 | S | Fixture mode in a deployed env serving fake sites | `FETCHER_FIXTURES` refused outside local/test (`settings.py:36-37`) | Low | — |

### 4.5 Database roles, RLS and `resolve_vendor_ref` (S14)

| ID | STRIDE | Threat | Current mitigation | Residual | Planned |
|---|---|---|---|---|---|
| T-D1 | E | Any DB role executes the BYPASSRLS SECURITY DEFINER function to map vendor refs across tenants | `REVOKE ALL … FROM PUBLIC` then `GRANT EXECUTE … TO onboardkit_app` (§5); pinned `search_path`; returns ids only | Low | — |
| T-D2 | I | Forgotten tenant context leaks rows | `current_setting('app.tenant_id', true)` → NULL matches nothing (`schema.sql:9-14`); FORCE RLS; composite `(tenant_id, id)` FKs | Low | RLS tests without the app layer as a CI gate (ADR-0016) |
| T-D3 | T/R | Tamper with decisions, events or audit | Append-only triggers + insert-only grants (`schema.sql:387-400`) | Low (`onboardkit_app` can UPDATE `audit_chain_heads`; the verifier detects a head/chain mismatch) | External anchoring |
| T-D4 | E | Platform role overuse | BYPASSRLS login only for admin routes; tenant create and list are written to `platform_audit_log` (2026-11-28); `resolve_vendor_ref` is a narrow ids-only SECURITY DEFINER read, documented as unaudited | Low–Med | — |
| T-D5 | I | PII in DBOS system tables (not tenant-scoped) | Payloads are ids/codes/numbers only (data-model.md "Tenancy and RLS") | Low | Lint on workflow payload types |

### 4.6 LLM and agent threats (S13)

The intake agent is the only LLM use in M1. Its output is a `ProfileDraft`; the merchant confirms it; `decide()` runs
in the policy engine. Agent chat copy is template text, not model text (`steps.py:212-213`), so no model-generated text
reaches merchants in M1.

| ID | OWASP | Threat | Current mitigation | Residual | Planned |
|---|---|---|---|---|---|
| T-L1 | LLM01 / ASI01 | Indirect prompt injection in a fetched merchant page steers the draft (e.g. a low-risk `industry_id`) | Pages fenced, escaped, capped at 8 000 chars (`untrusted.py:161-180`); 12 regex patterns after NFKC/entity/zero-width normalisation (`untrusted.py:40-131`); any hit emits `prompt_injection_suspected`, escalation-only, weight from the pack (`untrusted.py:146-154`; `packages/policy/src/onboardkit_policy/models.py:98-106`); `industry_id` constrained to the pack enum, unknown → `_unknown`/0.0 (`intake.py:102-107,171-174`); required checks still run | **Med** | Classifier signal + red-team suite with 100% recall gate (ADR-0015, Proposed, not built) |
| T-L2 | LLM01 | Direct injection in merchant chat | Same scan on merchant text (`intake.py:132-133`); text redacted, capped at 6 000 chars and fenced (`untrusted.py:208-211`, `anthropic_provider.py:85-86`) | Low (the merchant can misdescribe their business without the LLM; the LLM adds no authority) | As T-L1 |
| T-L3 | ASI01 (**flag**) | LLM-proposed `industry_id`, `segment`, `country`, volume become policy inputs once the merchant clicks confirm, unedited. The confirmer may be the adversary. This is the one place model output reaches `decide()` | Prohibited-industry auto-decline needs `confirmed` and confidence ≥ 0.6; low confidence → T3; unknown signal codes → T3 (`engine.py:62`); missing check → T3 (`engine.py:121`) | Med | **2026-11-28 (Q1):** pack list `policy.corroboration_required_industries` (`food_beverage`); an AI-proposed, unedited industry there gets `industry_uncorroborated` (T3) unless the merchant picked it (confidence 1.0, which the intake agent can no longer emit: capped at 0.99). No web-presence category-match signal exists yet |
| T-L4 | LLM02 | PII to the LLM | Regex redaction of email, card, SSN, EIN, SIN, phone, DOB, long numbers before every call, pages included (`untrusted.py:184-205`); identity data goes to the vendor-hosted flow; `offline` by default and in CI | **Med**: personal names and street addresses are not redacted, and the business name is sent by design | NER-based redaction; ZDR with the provider before real traffic (`infra/README.md:134`, a bootstrap step, not code) |
| T-L5 | LLM06 / ASI02 / ASI03 | Excessive agency or tool misuse | One tool, `record_output`, whose schema is the output (`anthropic_provider.py:4-11`); no tool touches decisions, limits, money, vault or fetcher; the agent holds no credentials | Low | — |
| T-L6 | LLM05 | Improper output handling (invented URL triggers a fetch; malformed output used) | JSON Schema + strict pydantic validation; any failure → deterministic offline fallback (`anthropic_provider.py:9-11`); `web_url` kept only if the merchant typed it (`intake.py:175-178`) | Low | — |
| T-L7 | LLM10 | Unbounded consumption / cost DoS | 60 000 tokens and $0.05 per session, 12 000 input tokens per call (`budget.py:59-62`); 10 calls per window per merchant (`budget.py:110-113`, keyed on `merchant_id`, `steps.py:294`); 1 024 output-token ceiling; ≤ 2 URLs per turn; console hard spend cap | Med: ledger and limiter are per-process memory (coordination.md "Known limitations"); new sessions are cheap (T-A5) | Redis-backed ledger; per-tenant budgets (ADR-0016) |
| T-L8 | LLM07 | System prompt leakage | Prompt holds no secrets or policy thresholds (`intake.py:46-62`) | Low | — |
| T-L9 | ASI06 / LLM04 | Memory or context poisoning | No long-term memory or retrieval; each turn re-reads the case's own transcript | Low | — |
| T-L10 | ASI08 | Cascading failure from LLM or vendor errors | LLM failure → offline provider; `decide` exceptions → T3 (`steps.py:626-630`); `fail_closed` never approves or declines (`steps.py:725-794`) | Low | — |
| T-L11 | ASI09 | Human-agent trust exploitation | Merchant-facing copy rendered from pack templates only (coordination.md, Policy note "Copy") | Low | Reviewer console evidence rules when it is built |
| T-L12 | LLM09 | Misclassification treated as fact | Draft is unconfirmed; low confidence → T3 | Low | Golden-set accuracy gate ≥ 90% (standards §2; not built) |

### 4.7 Supply chain and CI/CD (S15)

| ID | STRIDE | Threat | Current mitigation | Residual | Planned |
|---|---|---|---|---|---|
| T-C1 | T | Malicious dependency or action | Lockfiles + `uv lock --check`; SHA-pinned actions; base images pinned by digest (`docker-compose.yml:53,80,93`); OSV + nightly pip-audit/pnpm audit; Dependabot 7-day cooldown | Med (inherent) | — |
| T-C2 | T | Unsigned or sandbox-built image promoted to prod | cosign identity pinned to `images.yml@refs/heads/main` for prod; commit must be an ancestor of `origin/main` (`deploy.yml:98-131`) | Low | — |
| T-C3 | I | Secret committed | gitleaks PR + full history (`ci.yml:216-256`); settings reject dev defaults outside local/test | Low | — |
| T-C4 | E | Long-lived deploy credential | Org-scoped Fly token, 720 h expiry, GitHub Environment secret; prod needs reviewers (`infra/README.md:100,128-129`) | Med (no OIDC federation on Fly) | Workload identity federation if hosting changes |
| T-C5 | T | Policy pack change loosens risk without review | CODEOWNERS on `/packs/`, `/tenants/` (`.github/CODEOWNERS:8-9`); pack schema + guardrail validation in CI (`ci.yml:187`); bundle hash pinned per case | Low | Signed pack versions (standards A08) |
| T-C6 | — | Agent evals and red-team are not CI gates (standards §2 item 5) | None in `.github/workflows/*` | **High** against the standard | ADR-0015 eval runner and gates |

## 5. Mitigations added on 2026-11-28 (verified in code)

| Change | Verified at | Effect |
|---|---|---|
| `forward()` requires each token's stored field to be an allowed source for the vendor field (`ForwardOp.sources`), and all tokens to share one subject | `services/vault/src/onboardkit_vault/service.py:66-102` (sources map), `:266-271` (field and subject check), `:288-289` (422 `forward_tokens_invalid`) | Closes T-V2, T-V3 (mixing). Denied attempts are still audited before the error |
| `shred_subject` restricted to `SHRED_CALLERS = {"api"}` | `service.py:39-42`, `:318-319`, `:336-337` | Worker can no longer shred (T-V7). Cryptographic since per-caller keys (T-V1): the worker cannot sign as `api` |
| `REVOKE ALL ON FUNCTION resolve_vendor_ref FROM PUBLIC` before the grant to `onboardkit_app` | `packages/contracts/db/schema.sql:396-397`; `packages/core/src/onboardkit_core/migrations/versions/0001_initial.py:408-409` | Closes T-D1 for roles other than the app role |
| Webhook sources trust `mock`-recorded refs only when `VENDOR_MODE=mock` | `services/api/src/onboardkit_api/webhooks.py:42-46`, `:73-77`, `:106-112`; consumed at `routes/webhooks.py:63-68` | Closes T-W3 |
| Worker `mark_live` refuses a capture whose amount or currency differs from the order | `services/worker/src/onboardkit_worker/steps.py:858-877`; amount and currency passed from the webhook at `workflow.py:215-224` | Closes T-W5; a missing amount or currency is a mismatch too (G9, closed) |

## 6. Known gaps, accepted risks, discrepancies and open items

### 6.1 Known gaps and accepted risks

| ID | Gap | Why accepted now | Exit |
|---|---|---|---|
| G1 | No deployment; nothing here has been tested on Fly/Neon/Upstash | M1 ran on compose and an ephemeral CI stack | First sandbox deploy + ZAP baseline against it |
| G2 | Single region (`iad`), free tiers, no SLA (`infra/fly/*.toml`) | $20/month (D1, ADR-0007) | Paid tiers per ADR-0007 |
| G3 | Service-to-service auth is HS256 (per-caller keys at the vault since 2026-11-28), not mTLS; app-level mTLS at the vault boundary is planned, not built. Deviation from standards §7 per ADR-0003 | Budget rules out a mesh (ADR-0003) | Vault mTLS next |
| G4 | No KMS adapter; KEK in env (T-V6). Vault refuses `ENV=prod`, so prod vault cannot start today | M1 is local/CI only | KMS adapter before any persistent sandbox holds vendor test data |
| G5 | Rate limits keyed per IP for anonymous callers; LLM budget/limiter in process memory | No identity before claim; one worker instance | Redis-backed agent limits; per-tenant quotas; WAF |
| G6 | No WAF, no per-app egress firewall (infra/README.md gap table) | Fly free tier limits | Cloudflare proxy + WAF; platform egress controls |
| G7 | Privacy controls from ADR-0014 are **not built**: DSAR export/delete, retention jobs, legal hold, ADMT notices. Transcript and profile have no retention | ADR-0014 is Proposed | Accept ADR-0014, then build |
| G8 | ADR-0015 eval and red-team suites are **not built**; injection detection is regex only; ZDR not yet confirmed with the provider | ADR-0015 is Proposed; `offline` default | Accept ADR-0015; CI gates per standards §2 item 5 |
| G9 | **Closed 2026-11-28:** a completion without an amount or currency is treated as a mismatch (`mark_live`, `payment.amount_mismatch`) | — | — |
| G10 | Merchant session tokens cannot be revoked; claim/magic-link verify is a stub (link logged in local/test, `routes/cases.py:189-192`) | M1 | Magic-link verify endpoint + revocation |

### 6.2 Discrepancies between docs and code

| ID | Docs say | Code does | Suggested owner action |
|---|---|---|---|
| D1 | `decisions.inputs` "must not include business name, description or message text" (`docs/architecture/data-model.md:148`) | **Fixed 2026-11-28:** the worker now drops `business_name`, `description` and `web_url` before storing `inputs.profile` (`_IDENTIFYING_PROFILE_FIELDS` in `services/worker/src/onboardkit_worker/steps.py`; asserted in `services/worker/tests/test_workflow.py`). `decide()` never read them, so replay is unaffected | — |
| D2 | `infra/README.md:29` said sandbox uses its own managed KMS key | **README fixed 2026-11-28:** sandbox uses a random `DEV_KEK_B64`; prod needs the KMS adapter (not built) | Land the KMS adapter (G4) |
| D3 | Every `onboardkit_platform` use is written to `platform_audit_log` (`schema.sql:23-24`; data-model.md:33-34; `docker-compose.yml:203`) | **Resolved 2026-11-28:** `list_tenants` writes `tenants.listed`; docs narrowed to "writes and admin reads are audited; `resolve_vendor_ref` is a narrow SECURITY DEFINER read returning ids only" (`schema.sql` header, data-model.md) | — |
| D4 | Per-app secret lists in `infra/README.md:120-123` (e.g. Persona keys on vault, not on worker or api) | `build_providers()` in `VENDOR_MODE=sandbox` requires all of Persona, OpenSanctions and PayPal credentials (`factory.py:126-143`) and is called by api (`webhooks.py:104-106`), vault (`vault/app.py:68`) and worker (`worker/app.py:106`), so each process needs every vendor key; vault also needs none of Persona/PayPal | **Resolved 2026-11-28:** `build_providers(needs=...)` builds only the requested capabilities (api: Persona/PayPal webhook verification; worker: Persona inquiries, PayPal orders; vault: OpenSanctions, Middesk); README and checklist secret lists match | — |
| D5 | ADR-0006 revision: vault forwards to "allowlisted vendor endpoints" | Allowlist is per (vendor, operation) in code (`FORWARD_OPS`); vendor base URLs are fixed constants (`factory.py:34-38`), no egress allowlist at network level | Note only; consistent in intent |

### 6.3 Open items for Balaji

1. **Q1 (T-L3):** Decided yes and built 2026-11-28 (`industry_uncorroborated`). Open: which industries to list
   (today only `food_beverage`; `retail_goods` deliberately excluded to keep J1 at T1), and whether to build a
   web-presence category-match signal as a second form of corroboration.
2. **Q2 (T-V1/G3):** Done 2026-11-28: per-caller vault keys (`VAULT_API_SECRET`, `VAULT_WORKER_SECRET`) replace the
   shared key. Vault mTLS remains planned.
3. **Q3 (G4/T-V6):** Block any persistent sandbox deploy of the vault until the KMS adapter lands? Recommended: yes.
4. **Q4 (D1):** Resolved: `decisions.inputs` is categorical-only as of 2026-11-28 (see D1).
5. **Q5 (T-W4):** Done 2026-11-28: per-IP webhook budget, default 120/min (`WEBHOOK_RATE_LIMIT_PER_MINUTE`).
6. **Q6 (G7/G8):** Review ADR-0014 and ADR-0015 next; several residual Med/High rows here close only with them.

Review cadence: update this file with every new external interface (standards §3) and before the Phase 4 pen-test checklist.
