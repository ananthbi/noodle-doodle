# ADR-0006: Data stores and PII vault

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** standards §4, §6; FR-1.5, FR-9.x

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
