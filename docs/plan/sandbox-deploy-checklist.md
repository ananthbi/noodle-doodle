# Sandbox deploy checklist (what Balaji does by hand)

Status: 2026-11-28. Everything below is a one-time setup for the **sandbox** environment on Fly.io. Nothing here
is needed for CI: `ci`, `images` and `e2e` already prove M1 on every push. Do this only when you want a live URL.
Prod comes later and needs a KMS adapter that isn't built yet (the vault refuses `DEV_KEK_B64` in `ENV=prod`).

**On hold (decisions D9, D13, 2026-11-29):** this deploy comes after M2, and a hosted sandbox that keeps vendor test
data waits for a KMS adapter (not built yet). A throwaway demo on the mock vendors may skip KMS.

The full reference is `infra/README.md` → "One-time bootstrap". This page is the short, ordered version.
Prices are estimates; check them at setup. Expected cost: about $5/month (api + vault always on).

Never paste any secret into chat, a commit, an issue or a PR. Set them only in Fly and GitHub.

## 0. Before you start

- [ ] Install `flyctl` and log in: `brew install flyctl`, then `fly auth login`.
- [ ] Decide one prefix. The default below is `onboardkit-sandbox`. Fly app names are global, so if
      `onboardkit-sandbox-api` is taken, pick another prefix and use it everywhere.

## 1. Accounts (free tiers)

| # | Service | What to create | You'll get |
|---|---|---|---|
| 1 | Fly.io | Org `onboardkit-sandbox`, billing alert at $10 | Org name |
| 2 | Neon | Two projects: `onboardkit-sandbox-core`, `onboardkit-sandbox-vault`. Enable PITR | Two connection hosts |
| 3 | Upstash | One Redis DB (TLS) | `rediss://…` URL |
| 4 | Vendor sandboxes | PayPal Developer sandbox app; Persona sandbox (an inquiry template); OpenSanctions API key | Keys listed in step 4 |

Vendor note: `VENDOR_MODE=sandbox` (set in `infra/fly/*.toml`) needs all three vendor sandboxes. If you'd rather
not open those accounts yet, say so and I'll look at running the hosted sandbox on the built-in mock providers.
That isn't wired for Fly today.

## 2. Fly apps

```sh
PREFIX=onboardkit-sandbox
for app in api vault worker fetcher; do fly apps create "$PREFIX-$app" --org onboardkit-sandbox; done
for app in vault worker fetcher; do fly ips allocate-v6 --private -a "$PREFIX-$app"; done
```

## 3. Databases

In each Neon project, run the role setup from `infra/postgres/init/10-roles-and-databases.sh`:
- the core project gets the core roles;
- the vault project gets only the vault roles;
- also create the database `onboardkit_dbos_sys` in the core project (the worker's durable-workflow state).

Copy these connection strings. Use the pooled host for runtime roles and the direct host for migration roles.

| Name | Role | Project |
|---|---|---|
| `DATABASE_URL` | `onboardkit_app` (pooled, `postgresql+asyncpg://…`) | core |
| `PLATFORM_DATABASE_URL` | `onboardkit_platform` (pooled) | core |
| `MIGRATIONS_DATABASE_URL` | owner role (direct) | core |
| `VAULT_DATABASE_URL` | vault runtime role (pooled) | vault |
| `MIGRATIONS_VAULT_DATABASE_URL` | vault owner role (direct) | vault |

## 4. Secrets

Generate five random values on your Mac. Each must be different:

```sh
openssl rand -base64 48   # VAULT_API_SECRET     (api -> vault)
openssl rand -base64 48   # VAULT_WORKER_SECRET  (worker -> vault)
openssl rand -base64 48   # FETCHER_INTERNAL_SECRET
openssl rand -base64 48   # SESSION_JWT_SECRET
openssl rand -base64 32   # DEV_KEK_B64 (sandbox only; losing it makes all vault data unreadable)
```

Then set them. Each app gets only the vendor keys it uses (`build_providers(needs=...)`, threat model D4):

| App | Secrets |
|---|---|
| `$PREFIX-api` | `DATABASE_URL PLATFORM_DATABASE_URL MIGRATIONS_DATABASE_URL REDIS_URL VAULT_API_SECRET SESSION_JWT_SECRET WEB_ORIGIN` + `PERSONA_WEBHOOK_SECRET PAYPAL_CLIENT_ID PAYPAL_CLIENT_SECRET PAYPAL_WEBHOOK_ID` (webhook verification; PayPal's is an OAuth postback) |
| `$PREFIX-worker` | `DATABASE_URL REDIS_URL VAULT_WORKER_SECRET FETCHER_INTERNAL_SECRET SESSION_JWT_SECRET` + `PERSONA_API_KEY PERSONA_INQUIRY_TEMPLATE_ID PAYPAL_CLIENT_ID PAYPAL_CLIENT_SECRET` (inquiries, test orders) (+ `ANTHROPIC_API_KEY` only if you switch `LLM_PROVIDER` off `offline`) |
| `$PREFIX-vault` | `VAULT_DATABASE_URL MIGRATIONS_VAULT_DATABASE_URL VAULT_API_SECRET VAULT_WORKER_SECRET DEV_KEK_B64` + `OPENSANCTIONS_API_KEY` (+ optional `MIDDESK_API_KEY`) (sanctions/KYB forward) |
| `$PREFIX-fetcher` | `FETCHER_INTERNAL_SECRET` only |

Command form: `fly secrets set -a "$PREFIX-api" NAME=value NAME2=value2 …`. Use the same `VAULT_API_SECRET` value on
api and vault, and the same `VAULT_WORKER_SECRET` on worker and vault; the api never gets `VAULT_WORKER_SECRET` and
the worker never gets `VAULT_API_SECRET` (threat model T-V1). The fetcher never gets a vault key, and the api never
gets `FETCHER_INTERNAL_SECRET`. The vault never gets Persona or PayPal keys.

Start without a web front end: `WEB_ORIGIN` can be `https://$PREFIX-api.fly.dev` for now. Deploying the web app
(Cloudflare Pages or Vercel) is a later step in `deploy.yml`.

## 5. GitHub (repo → Settings)

- [ ] Environments → New → `sandbox`.
  - Secret `FLY_API_TOKEN`: the output of `fly tokens create org onboardkit-sandbox --expiry 720h`. It expires
    in 30 days; renew monthly.
  - Variable `FLY_APP_PREFIX`: `onboardkit-sandbox` (or your prefix).
- [ ] Packages: make the four `onboardkit-*` GHCR packages public (Fly pulls the signed images without
      credentials).
- [ ] Code security: turn on secret scanning + push protection and Dependabot alerts.

## 6. Deploy

Actions → **deploy** → Run workflow → branch `sandbox`, environment `sandbox`. It verifies the cosign signature
of each image, deploys vault → fetcher → worker → api, then checks `https://$PREFIX-api.fly.dev/healthz` and
`/readyz`. Tell me when it has run (pass or fail) and I'll read the result.

## Not needed now

- Prod (separate Fly org, Neon, Upstash and GitHub environment with required reviewers), plus a KMS adapter.
- Cloudflare DNS/WAF, Grafana/Sentry, a scheduled worker wake. All are listed in `infra/README.md`.
