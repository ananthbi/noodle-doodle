# ADR-0010: Authentication and authorization

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** standards §3 (A01, A07), §5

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
