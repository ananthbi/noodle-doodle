# ADR-0010: Authentication and authorization

- **Status:** Accepted (scope: M0–M2) · **Date decided:** 2026-11-26 · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 · **Related:** standards §3 (A01, A07), §5

## Context
Three principal types: merchants (public, low-friction), staff (analysts, policy owners, approvers), and services.
Broken access control is the #1 OWASP risk.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| **A. Managed OIDC provider (e.g. Auth0/Okta CIC, Clerk, or Cognito per ADR-0007) with passkeys + email magic link for merchants; SSO + MFA for staff; RBAC + attribute checks in a central policy layer; service identity via mTLS/workload identity** | Secure defaults; passkeys reduce account takeover; fast | Vendor cost/lock-in (contained by OIDC standard) |
| B. Self-built auth | Full control | High risk; not where differentiation lies |

## Recommendation
**Option A.** Roles: `merchant`, `analyst`, `senior_analyst`, `policy_author`, `policy_approver`, `auditor`, `admin`.
Object-level rules: merchants access only their cases; analysts only assigned/queued cases; approver ≠ author for
policy changes; `reveal` of PII requires purpose + step-up auth + audit. Authz enforced in one middleware layer with a
generated test matrix (every endpoint × role × ownership).

## Questions for Balaji
1. Preferred identity provider? (Recommendation follows the hosting choice in ADR-0007.)

## Revision 2026-11-26 (budget $20/mo, multi-tenancy, US/CA)
- **Tenant-scoped roles:** `platform_admin` (operator, platform-wide, audited) and `tenant_admin`, plus the existing roles (`analyst`, `senior_analyst`, `policy_author`, `policy_approver`, `auditor`), all scoped to a tenant. Every object-level check includes `tenant_id`.
- **IdP at $0:** Auth0 or Clerk free tier, with IdP **organizations mapped 1:1 to tenants** (verify free-tier org and MAU limits). Staff sign in with Google OIDC + MFA. Enterprise SAML SSO is a paid tier, documented as a gap.
- **Merchant identity (N2):** the merchant starts an anonymous chat session, and an email magic link claims it before the first PII field. Passkeys can be added after the claim.
- The authz test matrix adds a tenant dimension: endpoint × role × ownership × tenant.

## Consequences
- The central authz middleware sets the RLS tenant context (ADR-0016). Requests to tenant-scoped routes without a tenant context are rejected.
- Step-up auth for `reveal` and for platform-admin actions.

## Change log
- 2026-11-26: Gap fill for D1/D3; recommendation unchanged.

## Decision (filled on acceptance)
Accepted for milestones M0–M1 by Balaji on 2026-11-26, with the recommendation and revisions above, including the defaults in docs/plan/questions.md. Edits Balaji has mentioned but not yet sent may revise this through a superseding ADR.
Extended to M2 unchanged by Balaji on 2026-11-29.
