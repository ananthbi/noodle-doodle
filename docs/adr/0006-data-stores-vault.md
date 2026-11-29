# ADR-0006: Data stores and PII vault

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 · **Related:** standards §4, §6; FR-1.5, FR-9.x

## Context
We store cases, decisions, audit, packs, experiments, and highly sensitive PII (tax IDs, ID documents, selfies via
vendor references). We need deletion (crypto-shredding), AML legal hold, residency options and strict isolation.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| **A. PostgreSQL 16+ for core; separate PostgreSQL DB for the vault with per-subject data keys (KMS envelope encryption); S3-compatible object store for documents (SSE-KMS, presigned URLs); Redis for cache, rate limits, SSE fan-out, idempotency** | Proven, simple, strong constraints/RLS; crypto-shredding via key deletion; clear blast radius | We build the vault service (small) |
| B. Third-party vault (e.g. a PII vault vendor) | Faster, compliance features | Cost; another vendor DPA; less to show |
| C. Single DB with column encryption | Simplest | Weak isolation; harder deletion; larger blast radius |

## Recommendation
**Option A.** Vault API: `tokenize`, `reveal(purpose)` (audited, role-gated), `delete_subject` (crypto-shred), and
`hold(subject, reason, until)` for AML retention. Core DB stores tokens only. Documents are uploaded directly to
object storage via short-lived presigned URLs scoped to the vault. Vendor-collected data (e.g. Persona inquiries) is
referenced by vendor ID, not copied, unless policy requires.

## Consequences
- Every new PII field requires a RoPA entry and vault classification.
- Analytics uses de-identified events only.

## Questions for Balaji
1. EU data residency: design-only in v1 (recommended), or deploy an EU vault in v1 (more cost and complexity)?

## Revision 2026-11-26 (budget $20/mo, multi-tenancy, US/CA)
- **Hosting at $20/month:** Neon free, with **two separate projects** (core, vault) so vault credentials and data never share a project; Upstash Redis free; Cloudflare R2 (S3-compatible) for documents and audit anchors. One managed KMS key (KEK).
- **Multi-tenancy (ADR-0016):** `tenant_id` + RLS on all tenant-scoped core tables. Vault key hierarchy: KEK → per-tenant key → per-subject data keys. Tenant offboarding = crypto-shredding the tenant key.
- **Vault API additions:** `forward(token, vendor_endpoint, purpose)` (detokenize-and-forward to allowlisted vendor endpoints, ADR-0003); `delete_tenant(tenant)`.
- **Backup / DR options** (verify prices at setup):

  | Option | RPO / RTO | Extra $/mo |
  |---|---|---|
  | **R0 (recommended)**: Neon PITR + nightly dump to R2 + quarterly restore drill | Seconds–minutes / ~30 min (24 h / ~1 h if Neon is lost) | $0 |
  | R1: self-managed Postgres + WAL-G to R2 | ≤ 1–5 min / ≤ 1 h, including provider loss | ~$6–8 |
  | R2: managed HA + cross-region replica | ~0 / minutes | $50–100+ |

- **Residency:** with US/CA-only launch regions (D7), the EU vault becomes P2, design-only (question 1 answered).
- Workflow state (ADR-0005) lives in the core DB and is covered by the same backups.

## Change log
- 2026-11-26: Gap fill for D1/D3/D7; recommendation unchanged.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
