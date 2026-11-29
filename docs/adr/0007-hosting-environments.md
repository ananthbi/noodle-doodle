# ADR-0007: Hosting, environments and cost

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 (⚠ recommendation changed, see change log)
- **Deciders:** Balaji (product owner); Claude Code (author)
- **Related:** standards §1–2, §7; PRD §8, §10; ADR-0003, ADR-0005, ADR-0006, ADR-0011, ADR-0013; decisions D1, D2

## Context
Three environments (local, sandbox, prod) with isolation, IaC, OIDC from CI, private networking, service-to-service
trust, WAF and autoscaling. **Budget: $20/month total across all environments, free tiers wherever possible (D1).**
The repo is public (D2), so GitHub Actions minutes are free.

## Options considered
| Option | Pros | Cons | Est. monthly, all envs (verify at setup) | Reversibility |
|---|---|---|---|---|
| A. AWS: ECS Fargate, RDS, ElastiCache, S3, KMS, CloudFront + WAF, Organizations; Terraform | Most recognizable fintech stack | Far over budget: an ALB (~$16) or NAT gateway (~$32) alone exceeds it | ~$250–450+ | Medium |
| **B. Free-tier PaaS: Fly.io (api, worker, vault, fetcher) + Neon (Postgres) + Upstash (Redis) + Cloudflare (WAF, DNS, R2) + Vercel or Cloudflare Pages (web); OpenTofu where providers exist** | Fits the budget; scale-to-zero; fast DX; encrypted private network (Fly 6PN) | No SLA on free tiers; no service mesh; weaker "enterprise" signal; IaC coverage varies by provider | **~$13–17** | Medium: containers + Postgres + S3-compatible storage port to AWS |
| B′. Same as B with Google Cloud Run instead of Fly | Generous free tier; IAM-authenticated internal ingress (strong workload identity); GCP KMS ~$0.06/key | Python cold starts; private egress control for `fetcher` needs VPC config (may cost money) | ~$12–18 | Medium |
| C. GCP full (Cloud Run + Cloud SQL) | Simple serverless containers | Cloud SQL has no free tier (~$10+/mo minimum) | ~$25–40 | Medium |

## Recommendation
**Option B (free-tier PaaS).** The original ADR already named it as the budget fallback, and D1 makes it the only
viable option. Fly vs Cloud Run (B′) gets settled in an M0 spike that measures cold start, private networking and
`fetcher` egress control. Default: **Fly.io**, for simpler egress control and private networking.

**Environments.**
- **local:** Docker Compose (Postgres, Redis, mock vendors, OTel collector). `make dev` from a clean clone.
- **sandbox:** **ephemeral.** Each merge to `main` brings up the full stack on GitHub Actions runners (Docker
  Compose) and runs E2E, ZAP and k6 there. A persistent free-tier preview is optional.
- **prod:** separate Fly org, Neon projects, Upstash DB, R2 bucket, secrets and KMS key. Nothing is shared with
  sandbox. Promoted only by a tagged, approved release (ADR-0013).

**Budget table (all environments).**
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

Budget alerts at 50%, 80% and 100% of $20, where each provider supports them. LLM spend is capped hard in the
provider console. A monthly cost report is a CI artifact.

**Documented gaps vs the standards, with upgrade paths.**
| Standard | Gap at $20 | Mitigation now | Upgrade path |
|---|---|---|---|
| 99.9% availability | Free tiers have no SLA; cold starts | api + vault always-on; uptime monitoring; status page | Paid tiers / AWS (option A) |
| RPO ≤ 5 min / RTO ≤ 1 h | Holds except for a provider-wide outage (R0, ADR-0006) | PITR + nightly dump to R2 + restore drill | R1 WAL-G archiving (+~$7) |
| mTLS between services (§7) | No mesh | Encrypted private network + workload tokens + app-level mTLS at the vault boundary | Service mesh / ECS Service Connect + Private CA |
| Separate cloud accounts (§1) | Separate orgs/projects per provider instead | Separate credentials, keys, DBs | AWS Organizations |
| Load test on sandbox at 1,000 sessions (§8) | Runs on an ephemeral CI runner, not cloud infra | Proves design and code paths; results labeled as such | A dedicated perf environment on demand |

## Consequences
- IaC: OpenTofu for Cloudflare, Neon and Fly (verify provider maturity). Anything without a provider is scripted
  through CLIs in CI. No console changes.
- The interview story becomes "fintech-grade design at $20/month, with a priced upgrade path." That's a
  principal-level trade-off narrative.
- The prod demo has cold starts (ADR-0011 defines the cold-start SLI).

## Questions for Balaji
1. ~~Monthly budget ceiling?~~ Answered: $20 total (D1).
2. Do you have or want a domain for the demo (~$1/month)? Otherwise free platform subdomains are used.

## Change log
- 2026-11-26: ⚠ **Recommendation changed from A (AWS) to B (free-tier PaaS)** because of D1. AWS's minimum viable
  footprint exceeds $20/month by more than 10×. Added the itemized budget table, the environment model (ephemeral
  sandbox), the gap table with upgrade paths, and the Fly vs Cloud Run spike.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
