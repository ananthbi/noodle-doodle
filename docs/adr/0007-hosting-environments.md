# ADR-0007: Hosting, environments and cost

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** standards §1–2, §7; PRD §10

## Context
Three environments (local, sandbox, prod) with full isolation, IaC, OIDC from CI, private networking, mTLS, WAF and
autoscaling. This is a portfolio project, so cost matters, but "fintech standard" credibility is the point.

## Options considered
| Option | Pros | Cons | Est. monthly (sandbox + prod, light load) |
|---|---|---|---|
| **A. AWS: ECS Fargate, RDS PostgreSQL, ElastiCache, S3, KMS, Secrets Manager, CloudFront + WAF, separate accounts via Organizations; Terraform/OpenTofu** | Most recognizable fintech stack; every standard maps cleanly | Highest cost and setup effort | ~$250–450 (assumption; Claude Code to produce a priced estimate) |
| B. Managed PaaS: Vercel (web), Fly.io or Render (api/worker/vault), Neon (Postgres branches), Upstash (Redis), Cloudflare (WAF/R2) | Fast, cheap, scale-to-zero, great DX | mTLS/private networking weaker; less "enterprise" signal | ~$60–150 |
| C. GCP Cloud Run + Cloud SQL | Simple serverless containers, good IAM | Similar cost to AWS; less common in payments portfolios | ~$200–350 |

## Recommendation
**Option A for prod, with sandbox right-sized** (smallest instances, scheduled scale-down at night). If budget is the
constraint, choose B and document the gaps (private networking, mTLS) as explicit trade-offs with a migration path;
that is itself a good principal-level story.

## Consequences
- Option A: Claude Code writes Terraform modules for network, data, compute, edge, observability, budgets.
- Budgets and alerts per account from day one.

## Questions for Balaji
1. Monthly budget ceiling for sandbox + prod?
2. Do you have (or want) an AWS account with Organizations, and a domain name for the demo?
