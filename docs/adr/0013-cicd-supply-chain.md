# ADR-0013: CI/CD and software supply chain

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 · **Related:** standards §2, §3 (A03, A08)

## Context
Fully automated pipeline with automated tests, separate sandbox and prod, and supply-chain integrity (OWASP A03:2025).

## Options considered
| Option | Pros | Cons |
|---|---|---|
| **A. GitHub Actions: PR gates → auto-deploy to sandbox on `main` → tagged release promotes the same signed image to prod behind environment approval + canary; OIDC to cloud; SBOM (Syft), cosign signing, provenance attestations (SLSA level 2 target)** | Native to GitHub portfolio; free for public repos; widely understood | Actions must be pinned by SHA |
| B. GitLab CI / CircleCI | Mature | Off-platform for a GitHub portfolio |
| C. Argo CD GitOps | Strong for Kubernetes | Not needed without Kubernetes |

## Recommendation
**Option A** with the gate list in standards §2. Deploys verify signatures before rollout; rollback is automatic on
SLO burn during canary. Nightly: full ZAP scan, dependency audit, drift detection, eval regression on latest model.

## Questions for Balaji
1. Public or private repo? (Public maximizes the portfolio value; then secrets hygiene and the "no real PII" rule
   matter even more.)

## Revision 2026-11-26 (budget $20/mo, multi-tenancy, US/CA)
- **Public repo (D2, answers question 1):** unlimited free Actions minutes. Secrets hygiene (gitleaks, push protection) is critical, and fork PRs get no secrets.
- **Ephemeral sandbox (ADR-0007):** merge to `main` → full stack in Docker Compose on the runner → smoke, Playwright J1–J9, ZAP, k6 → report artifact. Prod promotion still uses the same signed image.
- **Pack bot-PR flow (D4, ADR-0002):** studio approval → bot PR → schema + guardrail validation → simulation report → bundle signing → publish. Target pipeline time < 30 min, so policy lead time stays under 1 day.
- **Canary on the PaaS:** Fly canary/bluegreen deploy strategy with automatic rollback on SLO burn (verify), or a two-step 10% → 100% rollout via machine counts.

## Consequences
- More of the pipeline runs on free runners, so CI wall-clock time is the main constraint to watch. Parallelize jobs.

## Change log
- 2026-11-26: Gap fill for D1/D2/D4; recommendation unchanged.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
