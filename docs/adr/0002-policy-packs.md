# ADR-0002: Policy packs as composable, versioned configuration

- **Status:** Proposed · **Date proposed:** 2026-11-26 · **Related:** PRD §5.3, §5.7; reference-prototype/packs

## Context
The platform must serve any industry in any supported region without code changes, and policy owners need to change
rules safely (simulate → approve → roll out → roll back).

## Options considered
| Option | Pros | Cons |
|---|---|---|
| A. Hard-coded rules per region | Simple at first | Every market/vertical is an engineering project; no simulation |
| B. OPA/Rego policies | Industry standard policy engine; strong tooling | Second language for policy owners; harder simulation/explanations; extra runtime |
| C. Commercial decisioning platform (e.g. Taktile, Alloy) | Mature UI | Vendor lock-in; cost; weak portfolio signal |
| **D. YAML packs (region × industry × segment + global policy), JSON-Schema validated, evaluated by a pure typed engine** | Readable by Risk/Product; trivially diffable; simulation is just replay; explanations built in | We own the evaluator (small, 100% tested) |

## Recommendation
**Option D**, proven in `reference-prototype/`. Effective policy = region ∪ segment ∪ industry checks; risk = pack
weights + signal weights; hard rules → thresholds → forced-review overrides. Packs are versioned by content hash +
semver, signed in CI, loaded immutably, and every decision records the version. Keep the evaluator interface narrow so
an OPA backend could be added later behind the same contract.

## Consequences
- CODEOWNERS on `packs/` (Risk + Product); four-eyes in the policy studio.
- Property tests: adding risk never produces a more permissive tier; restricted industries never auto-approve.
- Simulator uses the same engine (no logic drift between simulation and production).

## Questions for Balaji
1. Launch regions for v1: US, EU, UK (+ Canada via the studio demo)? Any others you want shown?
