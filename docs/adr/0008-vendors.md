# ADR-0008: Verification, payment and LLM vendors

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** PRD §7; FR-2.x, FR-5.x

## Context
The build must use real KYC/KYB/sanctions vendors (sandbox first), plus a payments sandbox and an LLM. Access models
differ: some are self-serve, others sales-gated. Verify each fact below against vendor docs at setup.

## Options and recommendation per capability
| Capability | Recommended | Why | Alternatives | Access |
|---|---|---|---|---|
| KYC (ID + selfie) | **Persona** | Hosted inquiry flow keeps raw ID data off our systems; strong case management; KYB via API too | Plaid IDV, Socure, Didit | Persona issues a sandbox key at sign-up ([docs](https://docs.withpersona.com/docs/api-keys)) |
| KYB US | **Middesk** | Direct Secretary of State + IRS TIN sources; async API + webhooks | Persona KYB | Sandbox at `api-sandbox.middesk.com` with test keys; accounts via sales ([docs](https://docs.middesk.com/build/api-keys)) |
| KYB international | **Persona KYB** | One vendor for EU/UK registries + UBO verification | Middesk (US only) | Same Persona account |
| Sanctions/PEP | **OpenSanctions `/match`** | Transparent data, scoring modes, cheap per query; self-host option (`yente`) | Persona watchlist reports, ComplyAdvantage | Trial credits with a business email ([api](https://www.opensanctions.org/api)) |
| Payments | **PayPal sandbox** (Orders v2 + webhooks) | Matches the target employer; free sandbox | Stripe test mode | developer.paypal.com |
| LLM | **Claude via Anthropic API** | Tool use + structured outputs; strong instruction-hierarchy behavior | Any provider behind the interface | API key; confirm zero-retention terms |
| Email | **Postmark** (sandbox/test stream) | Deliverability, simple API | Resend, SES | Self-serve |

Every vendor sits behind a provider interface with a contract-tested mock, so the build never blocks on access.

## Consequences
- The vendor matrix in the RoPA and sub-processor list must stay current.
- Webhook endpoints per vendor per environment; signature verification for each.

## Questions for Balaji
1. Can you create accounts this week: Persona, OpenSanctions (business email), PayPal Developer, Anthropic, Postmark?
2. Do you want to request Middesk access via sales (it strengthens the US KYB story), or start with Persona KYB only?
