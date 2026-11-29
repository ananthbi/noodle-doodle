# OnboardKit infrastructure

Owner: Platform lane. Decisions: [ADR-0007](../docs/adr/0007-hosting-environments.md) (hosting, environments, cost),
[ADR-0013](../docs/adr/0013-cicd-supply-chain.md) (CI/CD, supply chain), [ADR-0003](../docs/adr/0003-service-topology.md)
(topology), [ADR-0005](../docs/adr/0005-durable-workflows.md) (worker wake design), standards §1–2, §7–8, §10.

**Rule: no console changes.** All infra changes ship through the pipeline (`deploy.yml`). The one-time
bootstrap below creates accounts, apps and secrets. Those are the only manual steps, and each is recorded here.

## Layout

| Path | What |
|---|---|
| `docker/healthcheck.py` | Stdlib HEALTHCHECK probe for the Python images (slim images have no curl) |
| `docker/migrate.sh` | One-shot Alembic runner (compose `migrate`/`vault-migrate`, Fly `release_command`, CI) |
| `postgres/init/10-roles-and-databases.sh` | Local/CI roles + databases (`onboardkit`, `onboardkit_vault`, `onboardkit_dbos_sys`) |
| `otel/collector.yaml` | Local OpenTelemetry Collector (OTLP/HTTP :4318 → debug exporter) |
| `fly/{api,vault,worker,fetcher}.toml` | Fly.io app configs (image supplied at deploy time; nothing builds on Fly) |
| `scripts/license_check.py` | Dependency license gate used by `ci.yml` |

## Environments

| | local | sandbox | prod |
|---|---|---|---|
| Where | Docker Compose (`make dev`) | **Ephemeral** compose stack on the GitHub runner for every push to `main`/`sandbox` (`e2e.yml`). Optional persistent Fly preview via `deploy.yml` → `sandbox` | Fly.io (separate org) + Neon + Upstash + Cloudflare |
| Data | Synthetic only | Synthetic + vendor test identities | Real merchants (after the go-live gate) |
| LLM / vendors | `offline` / `mock` | `offline` in CI; real sandbox vendors on the persistent preview | `anthropic` / real |
| Secrets | `.env` (gitignored; defaults are dummies) | GitHub Environment `sandbox` + Fly org `onboardkit-sandbox` | GitHub Environment `prod` (required reviewers) + Fly org `onboardkit-prod` |
| KEK | `DEV_KEK_B64` (all-zero placeholder allowed) | Random `DEV_KEK_B64` (`openssl rand -base64 32`) held only by `vault`; the all-zero placeholder is refused. **No KMS adapter exists yet** | Requires a KMS adapter (ADR-0006, **not built**); the vault refuses to start in `ENV=prod` until then |

Sandbox and prod share nothing: separate Fly orgs, Neon projects, Upstash DBs, R2 buckets, KEKs (KMS keys once the
adapter lands), vendor credentials and GitHub Environment secrets.

## Local stack (`make dev`)

| Service | Port | Notes |
|---|---|---|
| web | 3000 | Next.js standalone; browser calls api on :8000 |
| api | 8000 | Starts after `migrate` (Alembic, owner role) completes |
| vault | 8100 | Starts after `vault-migrate`; the only service holding the vault DB URL and KEK |
| fetcher | 8200 | `FETCHER_FIXTURES` on (offline synthetic sites) |
| worker | 8300 | DBOS; `LLM_PROVIDER=offline` |
| mockserver | 8900 | Vendor emulator; fires signed webhooks at api |
| postgres | 5432 | Roles: `onboardkit_owner`, `onboardkit_app`, `onboardkit_platform`, `onboardkit_vault_owner`, `onboardkit_vault_app` |
| redis | 6379 | No persistence |
| otel-collector | (internal) 4318 | `docker compose logs otel-collector` |

Every published port binds to 127.0.0.1. App containers run as non-root (uid 10001; web uses `node`), with a
read-only root filesystem, `no-new-privileges` and all capabilities dropped. Other targets: `make test`, `make lint`,
`make typecheck`, `make validate-packs`, `make e2e`, `make load`, `make sbom`, `make down`.

## Pipeline

| Workflow | Trigger | Gates |
|---|---|---|
| `ci.yml` | PR, push `main`/`sandbox` | ruff, mypy --strict, unit + coverage gates (policy 100% branch; vault/worker ≥ 85%), `uv lock --check`, integration (Postgres + Redis service containers, real migrations), Spectral, JSON Schema metaschema, pack validation, web lint/typecheck/test/build, gitleaks, OSV-Scanner, Semgrep `p/default`, CodeQL, Trivy fs + config, Checkov, license denylist |
| `images.yml` | PR (build + Trivy only), push `main`/`sandbox` | Build 6 images → GHCR `sha-<git sha>`, BuildKit SBOM + provenance, Syft CycloneDX SBOM, cosign keyless sign + SBOM attestation, SLSA provenance attestation, Trivy image scan |
| `e2e.yml` | push `main`/`sandbox` | Compose up (`--wait`), `/healthz` smoke, Playwright journeys, k6 smoke (SLO gate in script), ZAP baseline + API scan, reports artifact |
| `deploy.yml` | manual (sandbox/prod), tag `vX.Y.Z` (prod) | Skips with a notice if `FLY_API_TOKEN`/`FLY_APP_PREFIX` are absent. Resolves `sha-<sha>` → digest, `cosign verify` (identity = this repo's `images.yml` on `main`/`sandbox`), `flyctl deploy --image <digest>` (no rebuild), canary for prod api, post-deploy smoke |
| `nightly.yml` | 06:17 UTC | Audit-chain verify (placeholder), OSV-Scanner, pip-audit, pnpm audit |

Action pins are full commit SHAs resolved from the upstream release tags with `git ls-remote` (the tag is in a
trailing comment). Base images are `tag@sha256:digest` resolved from the registries. Dependabot bumps both weekly,
with a 7-day cooldown.

## Budget ($20/month total, all environments, from ADR-0007)

| Item | Approach | $/mo |
|---|---|---|
| LLM (Claude API) | Console spend cap; small model for intake; prompt caching; offline provider in CI; real-model evals on demand | 6–8 |
| Compute: `api` + `vault` always-on (smallest machines) | Fly shared-CPU machines | ~5 |
| Compute: `worker` + `fetcher` | Scale-to-zero (ADR-0005 wake design) | 0–2 |
| KEK | One managed KMS key (GCP KMS ~$0.06 or AWS KMS $1) | 0–1 |
| Domain | One demo domain | ~1 |
| Postgres ×2 (core, vault) | Neon free, two projects | 0 |
| Redis / object store / WAF / CDN / DNS | Upstash free; Cloudflare R2 + free WAF/DDoS + DNS | 0 |
| Web | Vercel Hobby or Cloudflare Pages | 0 |
| IdP, observability, errors, email | Auth0 or Clerk free; Grafana Cloud free; Sentry free; Resend free | 0 |
| Sandbox | Ephemeral on GitHub Actions (public repo) | 0 |
| **Total** | Leaves $3–6 of headroom | **~$13–17** |

Budget alerts at 50%, 80% and 100% of $20 wherever the provider supports them (Fly org billing alerts, Anthropic
console spend cap = hard limit). A monthly cost report artifact is a follow-up (below).

**Cost estimate for this change (PL-1..PL-3):** **$0/month** incremental. GitHub Actions minutes and GHCR storage
are free for a public repo. The Fly configs encode the ADR-0007 sizing (api and vault: 1× shared-cpu-1x 256 MB
always-on, ~$2–2.5 each before free allowances; worker 512 MB and fetcher 256 MB scale to zero) but nothing is
deployed until the bootstrap below is done and `FLY_API_TOKEN` is set. These are estimates; check them against
Fly's current pricing at setup.

## Documented gaps vs the standards (ADR-0007, plus platform specifics)

| Standard | Gap at $20 | Mitigation now | Upgrade path |
|---|---|---|---|
| 99.9% availability | Free tiers have no SLA; cold starts | api + vault always-on; uptime monitoring; status page | Paid tiers / AWS (option A) |
| RPO ≤ 5 min / RTO ≤ 1 h | Holds except for a provider-wide outage (R0, ADR-0006) | PITR + nightly dump to R2 + restore drill | R1 WAL-G archiving (+~$7) |
| mTLS between services (§7) | No mesh | Encrypted private network (Fly 6PN WireGuard, Flycast) + short-lived internal HS256 tokens (`sub`/`aud`) + app-level mTLS at the vault boundary (planned) | Service mesh / ECS Service Connect + Private CA |
| Separate cloud accounts (§1) | Separate orgs/projects per provider instead | Separate credentials, keys, DBs | AWS Organizations |
| Load test on sandbox at 1,000 sessions (§8) | Runs on an ephemeral CI runner, not cloud infra | Proves design and code paths; results labeled as such | A dedicated perf environment on demand |
| OIDC from CI, no long-lived keys (§2) | Fly.io has no GitHub OIDC federation for deploys | Per-environment, org-scoped deploy token with an expiry (`fly tokens create org --expiry 720h`), stored only as a GitHub Environment secret and rotated monthly. GHCR uses the ephemeral `GITHUB_TOKEN`; cosign uses keyless OIDC | GCP Cloud Run (B′) or AWS with Workload Identity Federation |
| Default-deny egress per service (§7) | Fly has no per-app egress firewall | fetcher: in-app SSRF controls (IP pinning, private/metadata ranges blocked); vault: forward only to an allowlisted vendor endpoint map; internal apps have no public IPs | Cloud Run + VPC egress firewall, or AWS SGs/NACLs |
| Canary with automatic rollback on SLO burn (§2) | `flyctl deploy --strategy canary` rolls back on failed health checks only, not on SLO burn | Canary for prod api; post-deploy smoke; manual rollback = redeploy the previous signed digest | Burn-rate-gated promotion (Grafana alert → workflow) |
| WAF in front of public endpoints (§3) | Not wired in M0 | Fly edge TLS (1.2/1.3); api is the only public app | Cloudflare proxy + free WAF rules in front of `api` and `web` |

## One-time bootstrap (per environment; repeat for `sandbox` and `prod` with separate accounts)

1. **Fly.io:** create the org (`onboardkit-sandbox` / `onboardkit-prod`) and set a billing alert. Then:
   ```sh
   PREFIX=onboardkit-sandbox            # prod: onboardkit
   for app in api vault worker fetcher; do fly apps create "$PREFIX-$app" --org <org>; done
   # Internal apps: private Flycast IPv6 only. Never allocate public IPs.
   for app in vault worker fetcher; do fly ips allocate-v6 --private -a "$PREFIX-$app"; done
   ```
2. **Neon:** two projects per environment (core, vault). Create the roles from
   `postgres/init/10-roles-and-databases.sh` (owner + runtime roles; the vault project only gets the vault roles).
   Enable PITR. Use pooled connection strings for runtime roles.
3. **Upstash:** one Redis DB per environment (TLS `rediss://`).
4. **Secrets** (never in git, never in fly.toml):
   ```sh
   fly secrets set -a "$PREFIX-api"     DATABASE_URL=... MIGRATIONS_DATABASE_URL=... REDIS_URL=... VAULT_API_SECRET=... SESSION_JWT_SECRET=... OIDC_ISSUER=... OIDC_AUDIENCE=... PERSONA_WEBHOOK_SECRET=... PAYPAL_CLIENT_ID=... PAYPAL_CLIENT_SECRET=... PAYPAL_WEBHOOK_ID=... WEB_ORIGIN=... OTEL_EXPORTER_OTLP_ENDPOINT=...
   fly secrets set -a "$PREFIX-worker"  DATABASE_URL=... REDIS_URL=... VAULT_WORKER_SECRET=... FETCHER_INTERNAL_SECRET=... SESSION_JWT_SECRET=... ANTHROPIC_API_KEY=... PERSONA_API_KEY=... PERSONA_INQUIRY_TEMPLATE_ID=... PAYPAL_CLIENT_ID=... PAYPAL_CLIENT_SECRET=...
   fly secrets set -a "$PREFIX-vault"   VAULT_DATABASE_URL=... MIGRATIONS_VAULT_DATABASE_URL=... VAULT_API_SECRET=... VAULT_WORKER_SECRET=... DEV_KEK_B64=... OPENSANCTIONS_API_KEY=... [MIDDESK_API_KEY=...]
   fly secrets set -a "$PREFIX-fetcher" FETCHER_INTERNAL_SECRET=...
   # Three distinct random keys (`openssl rand -base64 48` each). The vault keys are per caller (threat model T-V1):
   # VAULT_API_SECRET goes to api and vault only, VAULT_WORKER_SECRET to worker and vault only, and the vault binds a
   # token's `sub` to the key that verified it, so api and worker cannot impersonate each other.
   # FETCHER_INTERNAL_SECRET goes to worker and fetcher only. The fetcher must never hold a vault key.
   # Vendor keys follow what each app calls (build_providers `needs`, threat model D4): api verifies Persona and
   # PayPal webhooks (PayPal verification is an OAuth postback, hence the client credentials); worker creates
   # Persona inquiries and PayPal orders; vault forwards to OpenSanctions and (optionally) Middesk. The worker and
   # api never get OPENSANCTIONS_API_KEY/MIDDESK_API_KEY; the vault never gets Persona or PayPal keys.
   # SESSION_JWT_SECRET is required by every core-settings process (api and worker); it must differ from the others.
   # DEV_KEK_B64 is a random 32-byte key (`openssl rand -base64 32`) until the KMS adapter lands (ADR-0006).
   ```
5. **GitHub** (repo settings; record each change in the PR that needs it):
   - Environments `sandbox` and `prod`, each with secret `FLY_API_TOKEN` (`fly tokens create org --expiry 720h`)
     and variable `FLY_APP_PREFIX`. `prod`: required reviewers, deployment branches/tags limited to `v*.*.*` and `main`.
   - Branch protection on `main` and `sandbox`: required checks (`ci`, `images`), require Code Owner review,
     signed commits, linear history, no force pushes.
   - Enable secret scanning + push protection, Dependabot alerts and security updates, and private vulnerability reporting.
   - GHCR packages: public (public repo), so Fly can pull the signed digests without registry credentials.
6. **Anthropic console:** set a hard monthly spend cap. Zero-data-retention per ADR-0015 before any real traffic.
7. **Cloudflare:** DNS (DNSSEC + CAA), proxy `api`/`web`, free WAF managed rules. Web on Cloudflare Pages or Vercel.

## Follow-ups (tracked; not in PL-1..PL-3)

- OpenTofu for Fly/Neon/Cloudflare + nightly drift detection (standards §1).
- Scheduled worker wake every 15 min (ADR-0005). GitHub runners can't reach Flycast, so use a Fly scheduled
  machine or `fly machine start` with a scoped token.
- Grafana Cloud wiring: golden-signal dashboards per service, agent metrics, funnel/TTFT, SLO burn-rate alerts,
  runbooks in `docs/runbooks/`.
- Monthly cost report as a CI artifact (provider billing APIs).
- Web deploy job (Cloudflare Pages/Vercel) in `deploy.yml`.
- Nightly ZAP full scan and eval regression on the latest model.
- Audit-chain verify against a persistent environment (replace the `nightly.yml` placeholder).
