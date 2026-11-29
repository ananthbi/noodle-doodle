# ADR-0003: Service topology: modular core + isolated vault, worker and fetcher

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 (M0–M1), 2026-11-29 (M2) · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 (gap fill + one addition, see change log)
- **Deciders:** Balaji (product owner); Claude Code (author)
- **Related:** PRD §8, §5.10; FR-1.2, FR-1.5, FR-2.3; standards §3 (A01), §5–7; ADR-0006, ADR-0007, ADR-0011,
  ADR-0016; decisions D1, D3

## Context
Requirements ask for microservices to fintech standards, at 1,000+ concurrent sessions and 10K merchants. That
scale is modest. The strong reasons to split services here are **security boundaries** (PII, untrusted web
content), **different runtime profiles** (long-running workflows vs request/response), and **independent scaling**.
New constraints: a **$20/month** budget across all environments (D1) and **multi-tenancy** (D3).

The original draft left one boundary without a home: FR-1.2 and standards A01 require a **sandboxed, egress-isolated
web fetcher**. Running it inside `worker` would give the process that holds LLM keys, DB credentials and vault
access an internet-wide egress path. That's the classic SSRF blast radius.

## Options considered
| Option | Pros | Cons | Cost at $20/mo budget | Reversibility |
|---|---|---|---|---|
| A. Monolith | Fastest to build; cheapest (1 always-on process) | PII blast radius; workflows compete with API latency; the fetcher shares credentials | ~$3/mo compute | Hard to split later without module discipline |
| B. Fine-grained microservices (8–12: intake, verify, policy, integrate, activation, studio, tenancy, …) | Looks enterprise | Distributed-systems overhead with no scaling need; slower delivery; more failure modes; each always-on service ~$2–3/mo | ~$20–30/mo compute alone (over budget) | Hard to merge back |
| **C. 5 deployables: `web`, `api` (modular core), `worker` (durable workflows), `vault` (PII), `fetcher` (untrusted web egress); `policy` as a shared pure package** | Clear security boundaries; API latency isolated from slow work; SSRF contained; small ops surface; modules extractable later | Needs module discipline inside `api` | ~$5–7/mo compute (api + vault warm; worker + fetcher scale to zero) | Easy: modules extract along existing boundaries |

## Recommendation
**Option C, now with five deployables.**

| Deployable | Responsibility | Network | Data access | Scaling |
|---|---|---|---|---|
| `web` | Next.js merchant app, reviewer console, policy studio, **tenant admin portal** | Public via CDN/WAF | None (calls `api`) | Static/edge, $0 |
| `api` | Modules: `tenancy`, `cases`, `sessions` (SSE), `webhooks` (ingress), `reviewer`, `studio`, `experiments`, `privacy` (DSAR) | Public behind WAF; private to `vault`/`worker` | Core DB (module-owned tables, RLS by tenant) | Always-on minimum 1; scale on concurrency |
| `worker` | Durable workflows (ADR-0005): agent steps, vendor calls, nudges, **policy simulations**, retention jobs | Private; egress allowlist (vendors, LLM API, PayPal) | Core DB; `vault` via scoped API | Scale-to-zero; woken by `api` or cron |
| `vault` | Tokenize, reveal(purpose), delete_subject, hold, tenant key hierarchy, **detokenize-and-forward** to allowlisted vendor endpoints | Private only; reachable from `api`/`worker`; egress only to allowlisted vendor PII endpoints | Vault DB + KMS only | Always-on minimum 1 |
| `fetcher` | Fetch public URLs for intake (FR-1.2): size/time caps, content-type allowlist, HTML → text, no JS execution | Called only by `worker`; internet egress with private ranges, link-local and metadata endpoints blocked; DNS-rebinding defense (resolve, then connect to the pinned IP) | **None**: no secrets, no DB, no vault | Scale-to-zero |

**Module discipline inside `api`.** Each module is a separate package with its own tables. There is no
cross-module table access, only module interfaces, and import-linter rules enforce this in CI. `api` and `worker`
share one core DB as one bounded context, and the worker uses the same module packages.

**Raw PII never passes through `worker` memory.** When a vendor needs a raw identifier (e.g. an EIN for Middesk),
`worker` asks `vault` to detokenize-and-forward to an allowlisted vendor endpoint, and gets back only the vendor's
response reference. ID documents and SSN/SIN go straight to vendor-hosted flows (Persona) where possible (FR-1.5).

**Service-to-service trust within $20/month.**
- AWS Private CA (needed for ECS Service Connect TLS) costs ~$50–400/month (verify), which rules out a service mesh.
- Instead: the platform's encrypted private network (Fly 6PN WireGuard, or Cloud Run IAM-authenticated internal
  ingress), per-service workload identity tokens, and **app-level mTLS with a self-managed CA at the vault
  boundary**, the one hop that carries PII. CI issues and rotates the certs.
- This is a documented deviation from standards §7 ("mTLS between internal services"), with an upgrade path to
  mesh mTLS when the budget allows. Final mechanism in ADR-0007.

**Extraction criteria** (when a module becomes its own deployable), any one of:
1. A load test shows the module degrades another module's p95 beyond its SLO.
2. It needs a different scaling or runtime profile.
3. A separate team owns it.
4. It's a distinct compliance boundary (the way `vault` and `fetcher` are now).

## Consequences
- The fintech-grade signal is in the vault and fetcher isolation, the contracts and the pipeline, not the service
  count. That's a principal-level judgment worth explaining in interviews.
- Load tests (ADR-0011) validate the topology against the NFRs in ephemeral CI environments.
- Policy simulations over 5K–50K synthetic merchants run as worker jobs, so they never touch API latency.
- Tenancy is a module (`tenancy`), not a service: tenant context is resolved in `api` middleware and propagated to
  `worker` and `vault` calls (ADR-0016).
- Threat model: `fetcher` is the main SSRF and untrusted-content boundary, and `vault` is the main data boundary.
  Both get dedicated STRIDE sections.
- **Cost impact:** ~$5–7/month of the $20 budget for compute.
  - `api` + `vault` always-on on the smallest machines: ~$5.
  - `worker` + `fetcher` scale to zero: ~$0–2.
  - `web` on a free tier: $0.
  - Dropping `fetcher` (folding it into `worker`) would save under $1/month and lose the SSRF boundary.

## Questions for Balaji
1. OK with **5** deployables (adding `fetcher`) instead of a larger microservice count? Recommended: yes. The
   addition is a security boundary, not a scaling split.
2. OK with the documented mTLS deviation (app-level mTLS at the vault boundary + an encrypted private network) given
   the $20 budget?

## Change log
- 2026-11-26: ⚠ Recommendation kept (option C), but **added a 5th deployable, `fetcher`**: FR-1.2's sandboxed fetcher had
  no home, and putting it in `worker` would expose credentials to an SSRF path. Also added the vault
  detokenize-and-forward proxy, the module and DB ownership rules, simulations as worker jobs, explicit extraction
  criteria, the tenant admin portal and `tenancy` module (D3), and the $20 cost impact with the mTLS deviation (D1).
- 2026-11-29: Extended to M2 by Balaji. Five deployables and the documented mTLS deviation confirmed (questions 1
  and 2). Service-to-vault tokens now use **one key per caller** (`VAULT_API_SECRET`, `VAULT_WORKER_SECRET`): the
  vault identifies the caller by the key that verified the token, so neither `api` nor `worker` can impersonate the
  other (threat model T-V1). Each service also builds only the vendor clients it uses, so it holds only those vendor
  keys. App-level mTLS at the vault boundary remains planned.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Accepted for M2 by Balaji on 2026-11-29, with the per-caller vault keys in the change log.
