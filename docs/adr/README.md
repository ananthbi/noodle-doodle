# Architecture Decision Records

**Process:** Claude Code drafts or updates an ADR (status `Proposed`) → presents it to Balaji (summary,
recommendation, impact of alternatives, cost) → Balaji accepts, amends or rejects → status updated with date.
**No implementation that depends on a Proposed ADR.** Superseding an ADR requires a new ADR that links back.

| # | Title | Status | Review batch |
|---|---|---|---|
| 0001 | Trust model: the model proposes, the policy decides | Accepted (M0–M2) | 1 |
| 0002 | Policy packs as composable, versioned configuration | Accepted (M0–M2) | 1 |
| 0003 | Service topology: modular core + isolated vault, worker and fetcher | Accepted (M0–M2) | 1 |
| 0004 | Languages and frameworks | Accepted (M0–M2) | 2 |
| 0005 | Durable workflow engine (⚠ now DBOS; was Temporal) | Accepted (M0–M2) | 2 |
| 0006 | Data stores and PII vault | Accepted (M0–M2) | 2 |
| 0007 | Hosting, environments and cost (⚠ now free-tier PaaS; was AWS) | Accepted (M0–M2) | 2 |
| 0008 | Verification, payment and LLM vendors | Accepted (M0–M2) | 3 |
| 0009 | API, webhook and event standards | Accepted (M0–M2) | 3 |
| 0010 | Authentication and authorization | Accepted (M0–M2) | 3 |
| 0011 | Latency budget and async agent architecture | Accepted (M0–M2) | 3 |
| 0012 | Observability and tamper-evident audit | Accepted (M0–M2) | 4 |
| 0013 | CI/CD and software supply chain | Accepted (M0–M2) | 4 |
| 0014 | Privacy architecture (GDPR, CCPA/CPRA, ADMT, residency) | Proposed | 4 |
| 0015 | LLM safety and evaluation | Accepted (M2) | 4 |
| 0016 | Multi-tenancy model (new, from decision D3) | Accepted (M0–M2) | 2 |

**2026-11-26 revision:** all ADRs were tightened after Balaji's decisions D1–D8 (see `docs/plan/questions.md`):
a $20/month budget, multi-tenancy, Git as the source of truth, and US/CA in one `na` region. Two recommendations
changed (⚠), and each ADR has a change log explaining why.

**2026-11-26 acceptance:** Balaji accepted the ADRs needed through milestone M1 (0001–0013, 0016). 0014 (privacy
architecture) and 0015 (LLM safety/evals) stay Proposed. Their M4/M2 features must not be built until they're
reviewed. M1 uses only the baseline controls in the engineering standards (no PII in logs or LLM calls, vault
tokenization).

**2026-11-29:** Balaji extended 0001–0003 to M2 (with the corroboration rule and per-caller vault keys in their
change logs). The same day Balaji accepted 0015 (evals and red-teaming) for M2 and extended 0004–0013 and 0016 to M2 unchanged.
Only 0014 (privacy, M4) remains Proposed.
