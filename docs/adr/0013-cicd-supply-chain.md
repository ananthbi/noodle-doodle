# ADR-0013: CI/CD and software supply chain

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** standards §2, §3 (A03, A08)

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
