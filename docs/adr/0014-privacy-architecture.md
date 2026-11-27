# ADR-0014: Privacy architecture (GDPR, CCPA/CPRA, ADMT, residency)

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Revised:** 2026-11-26 · **Related:** standards §4; PRD §5.9, §9

## Context
- GDPR/UK GDPR: lawful basis, minimization, data subject rights, Art. 22 safeguards for automated decisions, DPIA,
  international transfers.
- CCPA/CPRA: notice at collection, sensitive PI (SSN, government ID) limits, consumer rights. The CPPA's regulations
  on ADMT, risk assessments and cybersecurity audits took effect 2026-01-01; businesses using ADMT for "significant
  decisions" (including financial services) must comply with the ADMT requirements by **2027-01-01** (pre-use notice,
  opt-out/appeal, risk assessment). Confirm the current text with counsel.
- AML record-keeping obligations conflict with erasure requests and must be handled as restriction, not deletion.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| **A. Privacy by design in the platform: vault + crypto-shredding, RoPA-as-code, DSAR APIs, retention engine, ADMT notices + human appeal, residency-ready vault routing** | Demonstrable, testable, strong differentiator | Build effort (~1 milestone) |
| B. Policy documents only | Cheap | Not demonstrable; weak story |

## Recommendation
**Option A.** Residency: v1 routes EU subjects' PII to an EU vault *configuration* (design + tests), with deployment of
a physical EU vault as P2 unless Balaji wants it in v1. Legal review is explicitly required before any live data.

## Questions for Balaji
1. EU vault deployment in v1 or P2?
2. Any counsel or privacy advisor you can ask to review the notice text and DPIA template before the demo?

## Revision 2026-11-26 (budget $20/mo, multi-tenancy, US/CA)
- **Jurisdictions for v1 (D7: US and Canada):** CCPA/CPRA incl. ADMT (2027-01-01); Canada **PIPEDA**; **Quebec Law 25** (notice when a decision rests exclusively on automated processing, plus the right to have it reviewed); AML retention under **FINTRAC/PCMLTFA** and the US **BSA** (generally 5 years). GDPR/UK GDPR stay in the design for future expansion. EU residency becomes P2, design-only (question 1 answered).
- **Controller/processor (Q5):** each tenant is the controller for its merchants' data, and the operator is the processor. A DPA template per tenant; DSARs are routed to the owning tenant.
- **Tenant offboarding:** crypto-shred the tenant key hierarchy, except records under legal hold (ADR-0016).
- **Language:** fr-CA notices for Quebec merchants are P1, flagged for legal review (N7).

## Consequences
- Builds the DSAR, retention and notice features for US/CA first; EU-specific transfer tooling waits until EU is a launch region.

## Change log
- 2026-11-26: Gap fill for D3/D7; recommendation unchanged.

## Decision (filled on acceptance)
