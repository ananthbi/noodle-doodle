# Engineering standards (non-negotiable)

Applies to every PR, every agent and every environment. If a standard conflicts with an Accepted ADR, the ADR wins
and this file is updated in the same PR. Each standard maps to an automated check where possible; "CI:" names the gate.

---

## 1. Environments

- **local = dev.** Docker Compose brings up the full stack (Postgres, Redis, workflow engine dev server, mock vendors,
  OTel collector). `make dev` must work from a clean clone in < 10 minutes. No cloud credentials required by default.
- **sandbox** and **prod** are separate cloud accounts/projects, with separate secrets, KMS keys, databases and vendor
  credentials. **Nothing is shared between sandbox and prod.**
- Config via environment variables (12-factor); secrets from the cloud secret manager only. `.env.example` is committed;
  `.env` never is. CI: gitleaks.
- Infrastructure as code for sandbox and prod (Terraform/OpenTofu or the PaaS's IaC per ADR-0007). No console changes;
  drift detection runs nightly.
- Prod data never flows to lower environments. Lower environments use synthetic data and vendor test identities only.

## 2. CI/CD (fully automated)

Trunk-based development, short-lived branches, PRs required, `main` always deployable.

**On every PR (must all pass to merge):**
1. Format + lint (ruff/black or eslint/prettier) and type check (mypy --strict / tsc --strict)
2. Unit tests, coverage ≥ 85% on domain packages (policy engine, vault, orchestrator): **100% branch coverage on the policy engine**
3. Contract tests: OpenAPI schema lint (Spectral) + Schemathesis property tests against the API; consumer-driven
   contract tests for vendor adapters against recorded sandbox responses
4. Integration tests with Testcontainers (Postgres, Redis, workflow engine)
5. **Agent evals:** golden set (merchant fixtures → expected industry/tier/forced-review). Hard gate: **0 false
   auto-approvals**; classification accuracy ≥ 90%; injection detection recall 100% on the attack set
6. Security: Semgrep + CodeQL (SAST), OSV-Scanner/Dependabot (SCA), gitleaks (secrets), Trivy (container + IaC),
   Checkov (IaC policy), license check
7. Migrations: forward-only, expand/contract checked; `alembic upgrade` + `downgrade -1` dry run on a fresh DB
8. Build images; generate SBOM (Syft, CycloneDX); sign with cosign (keyless, OIDC)

**On merge to `main` → sandbox (automatic):**
deploy → smoke tests → Playwright E2E (journeys J1–J9) → OWASP ZAP baseline + API scan → k6 load test (SLO gate:
p95 < 500 ms) → publish report artifact. Any failure auto-rolls back and blocks promotion.

**Release to prod:** semver tag → same signed artifact promoted (no rebuild) → GitHub Environment approval
(required reviewer) → progressive rollout (canary 10% → 100%) with automatic rollback on SLO burn → post-deploy smoke.

- CI authenticates to cloud via **OIDC federation**; no long-lived cloud keys in CI.
- Branch protection: required checks, signed commits, CODEOWNERS for `packs/`, `infra/`, `services/vault/`,
  `docs/adr/`.
- Dependency updates are automated weekly; base images pinned by digest.

## 3. Security (OWASP-aligned)

Target: OWASP ASVS Level 2. Threat model (STRIDE + OWASP Agentic threats) maintained in `docs/security/threat-model.md`
and updated with every new external interface.

| OWASP Top 10:2025 | Controls |
|---|---|
| A01 Broken Access Control (incl. SSRF) | Deny-by-default authz middleware; object-level checks on every resource (merchant can access only own case; analyst by role and assignment); RBAC + attribute checks; web fetcher in isolated egress-allowlisted service, blocks private IP ranges and metadata endpoints; tests for IDOR on every endpoint |
| A02 Security Misconfiguration | Hardened IaC modules; CSP (no unsafe-inline in prod), HSTS preload, secure cookies, CORS allowlist; debug off; Checkov/Trivy gates |
| A03 Software Supply Chain Failures | Lockfiles, pinned digests, SBOM, cosign signing + verification at deploy, SCA gates, minimal base images, Renovate/Dependabot |
| A04 Cryptographic Failures | TLS 1.3 (1.2 minimum) everywhere; KMS envelope encryption for PII; AES-256-GCM; no custom crypto; key rotation; HMAC-SHA256 tokens |
| A05 Injection | Parameterized queries only (ORM/SQL params); output encoding; schema validation on all inputs (Pydantic/Zod); prompt injection handled per LLM section |
| A06 Insecure Design | ADRs + threat model before build; abuse cases in backlog; policy engine as the only decision path |
| A07 Authentication Failures | OIDC (merchant: passkeys/WebAuthn + email magic link; staff: SSO with MFA); short-lived sessions; rotation on privilege change; rate-limited login |
| A08 Software or Data Integrity Failures | Signed artifacts; verified webhooks (HMAC + timestamp + replay window); hash-chained audit log; signed policy pack versions |
| A09 Logging & Alerting Failures | Structured logs with PII redaction at source; security events (authz denials, injection signals, admin actions) alerted; logs immutable for 1 year |
| A10 Mishandling of Exceptional Conditions | Fail closed on policy/vendor errors (→ review, never approve); RFC 9457 problem responses with no stack traces; timeouts + circuit breakers on all outbound calls |

**OWASP API Security Top 10 (2023):** object/property-level authz tests, rate limits and quotas per principal, pagination
caps, request size limits, no mass assignment (explicit DTOs), inventory of all endpoints in OpenAPI (no shadow APIs).

**LLM and agent security (OWASP Top 10 for LLM Applications; OWASP Top 10 for Agentic Applications):**
- The model has **no tools that change decisions, limits or money**. Tool allowlist per agent; tool inputs validated.
- Untrusted content is fenced, size-capped and escaped; injection heuristics + a classifier produce a risk signal.
- Structured output only (JSON schema), validated; on validation failure → deterministic fallback, never "best guess".
- Token and cost budgets per session (unbounded consumption); per-merchant rate limits on agent turns.
- No PII to the LLM: redaction/tokenization before every call; provider with zero data retention and no training.
- Every agent step traced (inputs hashed, outputs logged after redaction) for audit and evals.
- Red-team suite (injection, jailbreak, data exfiltration, tool misuse) runs in CI as part of evals.

**Other:** CIS benchmarks for cloud accounts; WAF in front of public endpoints; DDoS protection at the edge; quarterly
dependency review; pen test before the prod go-live gate.

## 4. Privacy and data protection (GDPR, UK GDPR, CCPA/CPRA)

- **Data inventory (RoPA)** in `docs/privacy/ropa.md`: each data element → purpose, lawful basis, retention, location,
  processors. PRs that add a PII field must update it (CODEOWNERS on schema + RoPA).
- **Lawful bases:** KYC/KYB/sanctions = legal obligation (AML); onboarding = contract; fraud signals = legitimate
  interest (LIA documented); marketing nudges = consent where required.
- **Minimization:** collect only what the composed policy requires; progressive disclosure is a privacy control too.
- **PII vault:** all direct identifiers and documents live in the vault service (separate DB, separate KMS key per
  tenant/data subject). Other services store tokens only. Raw values are never logged, cached, sent to analytics
  or sent to the LLM.
- **Sensitive PI (CPRA):** SSN/government IDs/biometrics are used only for verification; "limit use" honored by design.
- **Automated decisions:** pre-use ADMT notice; human review and appeal on every adverse outcome; GDPR Art. 22
  safeguards; written risk assessment (CPRA regs) + DPIA before prod go-live.
- **Data subject rights:** access/export (JSON + PDF), correction, deletion, opt-out of ADMT → human review. SLA tracked:
  GDPR 1 month, CCPA 45 days. Deletion = crypto-shredding vault keys, except records under **AML legal hold**
  (typically 5 years after the relationship ends), which are restricted rather than deleted.
- **Retention:** schedule per data class enforced by a daily job; abandoned applications purged after 90 days.
- **Transfers and residency:** EU merchants' PII can be pinned to an EU region (design in v1; implementation per
  ADR-0014). Vendors under DPAs + SCCs. A sub-processor list is published.
- **Breach readiness:** incident runbook; GDPR 72-hour notification path; CCPA notice templates.
- **Privacy UX:** notice at collection before the first field, plain-language purposes, no dark patterns, cookie
  consent only if non-essential cookies are used (avoid them).

## 5. API standards

- **REST over HTTPS**, resource-oriented, described in **OpenAPI 3.1** (single source of truth; generated clients/types).
  Spec-first: the OpenAPI change merges before the implementation.
- Versioning: URI major version (`/v1`), additive changes only within a version; deprecation via `Deprecation` and
  `Sunset` headers.
- **Idempotency:** every POST that creates or mutates takes an `Idempotency-Key` header (stored 24h, same response
  replayed).
- Errors: **RFC 9457** `application/problem+json` with stable `type` URIs and error codes; no internals leaked.
- Pagination: cursor-based (`limit` ≤ 100, opaque `cursor`); filtering/sorting via an allowlist.
- Standards for values: timestamps RFC 3339 UTC; money as integer minor units + ISO 4217 currency; countries ISO 3166-1
  alpha-2; languages BCP 47; IDs are prefixed UUIDv7 strings (`case_…`, `mrc_…`).
- Rate limiting per principal with `RateLimit` / `RateLimit-Policy` headers and 429 + `Retry-After`.
- **Webhooks (outbound and inbound):** Standard Webhooks spec: HMAC-SHA256 signature, timestamp, 5-minute replay
  window, idempotent consumers, retries with exponential backoff, and a dead-letter queue.
- **Events:** CloudEvents 1.0 envelope, JSON Schema per event type, versioned (`com.onboardkit.case.decided.v1`).
- Auth: OAuth 2.1 / OIDC bearer tokens (JWT, short-lived, audience-restricted); service-to-service via mTLS + workload
  identity. Sensitive staff operations require step-up auth.
- Tracing: W3C Trace Context (`traceparent`) propagated through every hop, including workflow activities and vendor calls.
- Streaming: Server-Sent Events for agent and case updates (reconnect with `Last-Event-ID`).

## 6. Database standards

- PostgreSQL (version per ADR-0006). Snake_case; plural table names; every table has `id` (UUIDv7), `created_at`,
  `updated_at` (`timestamptz`), and `version` (optimistic locking) where mutable.
- Constraints in the DB: FKs, NOT NULL, CHECK for enums/states, unique keys for idempotency.
- **No raw PII outside the vault schema/DB.** Columns holding tokens are named `*_token`.
- Migrations: Alembic (or ADR choice), forward-only in prod, expand/contract for breaking changes, reviewed by CODEOWNERS.
- Row-Level Security for multi-tenant tables (platform → merchant isolation) as defense in depth.
- Audit log: append-only table, hash-chained, write-only DB role; periodic chain verification job with alerting.
- Indexes justified by query plans; `pg_stat_statements` monitored; no query > 100 ms p95 at 50K cases (CI perf test).
- Connection pooling (PgBouncer or equivalent); statement timeouts set; read replica for analytics in prod (P1).
- Backups: PITR enabled; restore tested quarterly (RPO ≤ 5 min, RTO ≤ 1 h).

## 7. Network and transport

- TLS 1.3 preferred, 1.2 minimum, modern cipher suites only; HSTS with preload; certificate management automated.
- **mTLS between internal services** (service mesh or platform-native) with workload identities; no plaintext hops.
- HTTP/2 (or HTTP/3 at the edge where supported). Keep-alive and connection reuse for vendor clients.
- Private networking for data stores (no public endpoints); security groups / network policies least-privilege.
- Egress: default-deny; allowlist per service (vendors, LLM API, PayPal sandbox). The web fetcher has its own
  isolated egress path.
- DNSSEC and CAA records on public domains.

## 8. Performance and scale

- SLOs: sync API p95 < 500 ms / p99 < 1 s; agent ack < 300 ms; first token p95 < 1.5 s; availability 99.9%.
- **Latency budget per sync request (p95):** edge/WAF 40 ms · auth 20 ms · handler 60 ms · DB 80 ms · cache 10 ms ·
  serialization 20 ms · headroom ~270 ms. Anything slower must be async.
- Load tests (k6) in CI on sandbox: 1,000 concurrent sessions (SSE + turn every 20 s), 10K merchants seeded, 30-minute
  soak; spike test to 2,000. Results stored as artifacts and trend-tracked.
- Horizontal autoscaling on CPU + request concurrency; workers scale on queue depth.
- LLM capacity: request-rate and token budgets sized for peak (about 50 turns/s at 1,000 sessions); circuit breaker →
  offline fallback provider; prompt caching enabled.
- Caching: packs and compiled policy in memory (versioned); idempotency and rate-limit state in Redis.

## 9. Code quality and testing

- Test pyramid: unit (fast, many) → contract → integration → E2E (journeys) → evals → load → security.
- TDD for the policy engine and vault. Property-based tests (Hypothesis) for policy composition and tier monotonicity
  (more risk never yields a more permissive tier).
- Each PR: small (< 400 changed lines excluding generated code), one purpose, linked to a backlog item, description
  with test evidence.
- ADR required for: a new service, datastore, vendor, external interface, auth change, or anything touching the trust
  model.

## 10. Observability and operations

- OpenTelemetry SDK in every service; traces, metrics and logs correlated by trace ID and case ID (case ID is not PII).
- Golden-signal dashboards per service; SLO burn-rate alerts; on-call runbooks in `docs/runbooks/`.
- Agent observability: per-step spans, model, tokens, cost, latency, validation failures, fallback rate.
- Business metrics: funnel, TTFT, auto-decision rate, review SLA, false-approve rate from analyst overrides.
- Error tracking (Sentry or equivalent) with PII scrubbing.
