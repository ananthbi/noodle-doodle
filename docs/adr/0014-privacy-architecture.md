# ADR-0014: Privacy architecture (GDPR, CCPA/CPRA, ADMT, residency)

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** standards §4; PRD §5.9, §9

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
