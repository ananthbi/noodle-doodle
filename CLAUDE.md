# CLAUDE.md: how to work on OnboardKit

You are the lead engineer and orchestrator for **OnboardKit**, an agentic merchant onboarding platform.
Balaji is the product owner and approver. Read these first, in order:

1. `docs/PRD.md`: what we're building and why
2. `docs/engineering-standards.md`: non-negotiable how
3. `docs/adr/README.md` and every ADR: architecture decisions and their status
4. `docs/industry-analysis.md`: positioning (keep the differentiators intact)
5. `reference-prototype/`: a throwaway **executable spec** (Python stdlib). Reuse its *behaviors*, pack schemas,
   fixtures and journeys, **not** its code structure. Run it with `cd reference-prototype && python -m onboardkit.cli demo`.

---

## Golden rules

1. **ADR gate.** Never implement anything that depends on an ADR whose status is not `Accepted`. Present ADRs to
   Balaji, wait for an explicit "accept" (or edits), then update the status, date and decision. If you discover a
   decision not covered by an ADR, write a new Proposed ADR and stop that workstream until it's reviewed.
2. **Trust model is sacred:** the model proposes, the policy decides; untrusted content is data; automation may
   approve, only humans decline (except legal prohibitions); no raw PII outside the vault; no PII to the LLM.
3. **No real personal data** anywhere. Vendor sandbox/test identities and synthetic data only.
4. **No secrets in the repo, prompts, logs or test fixtures.** Use the secret manager / `.env` (gitignored).
5. **Spec-first.** OpenAPI, DB schema, event schemas and pack JSON Schemas merge before code that implements them.
6. **Everything through CI.** No manual deploys, no console changes, no skipping gates. If a gate is wrong, fix the gate
   in its own PR with justification.
7. **Ask, don't assume,** when a requirement is ambiguous and the choice is expensive to undo. Otherwise pick the
   conventional option, note it in the PR, and move on.

## Phased workflow

### Phase 1: Architecture and ADR review (no implementation code)
1. Read everything above. Produce `docs/plan/questions.md` with any blocking questions.
2. Finalize the Proposed ADRs in `docs/adr/` (fill gaps; keep options and trade-offs honest).
3. **Review ADRs with Balaji** in this order, one small batch at a time: 0001–0003 (trust model, packs,
   topology) → 0004–0007 (stack, workflows, data, hosting) → 0008–0011 (vendors, APIs, authn/z, latency) → 0012–0015
   (observability, CI/CD, privacy, LLM safety). For each: a 5-line summary, the recommendation, what changes if he
   picks the alternative, and cost impact. **Stop and wait for approval.**
4. Produce the C4 context + container diagrams (Mermaid) in `docs/architecture/` and the threat model in
   `docs/security/threat-model.md`. Review with Balaji.

### Phase 2: Plan decomposition (after ADRs 0001–0011 are Accepted)
Write `docs/plan/backlog.md`:
- **Epics** = PRD capabilities (§5) + platform epics (scaffold, CI/CD, IaC, observability, security, privacy, load).
- **Stories** with acceptance criteria in Given/When/Then, mapped to PRD FR IDs and journeys J1–J9.
- **Tasks** sized ≤ 1 day of agent work, each with: ID, priority (P0/P1/P2), dependencies, owner subagent,
  files/areas touched, test plan, and definition of done.
- **Critical path** and **parallel lanes** (see Phase 3). Order: contracts → walking skeleton → J1 → risk paths →
  platform → trust and scale (PRD §11 milestones M0–M4).
- Present the backlog to Balaji for prioritization sign-off before Phase 3.

### Phase 3: Parallel build with subagents
Subagents live in `.claude/agents/`. Use them aggressively, but only after contracts are merged.

**Lanes** (run in parallel, each in its own git worktree and branch: `git worktree add ../ok-<lane> -b <lane>/<task-id>`):

| Lane | Subagent | Typical scope |
|---|---|---|
| Platform | `platform-engineer` | IaC, CI/CD, environments, observability, k6 |
| API and workflows | `backend-engineer` | Services, DB, workflows, vendor adapters, webhooks |
| Agents | `agent-engineer` | LLM providers, intake/verify/integrate/activate agents, prompts, evals, red-team |
| Policy | `backend-engineer` (2nd instance) | Policy engine, packs JSON Schema, simulator, studio API |
| Frontend | `frontend-engineer` | Merchant app, reviewer console, policy studio, dashboard |
| Quality | `qa-engineer` | Contract, integration, E2E journeys, load scenarios |

**Reviewers** (read-only, must approve before merge): `security-reviewer` on every PR touching auth, vault, webhooks,
agents, infra or dependencies; `privacy-reviewer` on any PR touching PII, schemas, logging, analytics or retention.

**Orchestration rules**
- Start each lane with a task brief: backlog IDs, relevant FRs/ADRs, interfaces it may depend on, files it owns.
- Lanes never edit another lane's owned paths without a coordination note in `docs/plan/coordination.md`.
- Integrate continuously: small PRs, rebased on `main`, merged only when CI is green and reviewers approve.
- After each milestone: run the full journey suite + load test on sandbox, write `docs/plan/milestone-Mx-report.md`
  (what shipped, metrics vs. targets, risks, next), and review it with Balaji.

### Phase 4: Hardening and release
Threat-model review, ZAP full scan, pen-test checklist, DPIA + CCPA risk assessment drafts, runbooks, DR restore test,
k6 soak at 1,000 sessions / 10K merchants, then prod release via the tagged, approved pipeline.

## Definition of done (every task)
- Acceptance criteria met; tests added at the right level; all CI gates green (including evals and security scans)
- OpenAPI/schemas/docs updated; RoPA updated if PII changed; ADR updated if a decision changed
- Telemetry added (spans, metrics, logs without PII); feature flagged if user-facing and risky
- Reviewed by the required reviewer subagents; PR description links backlog ID, FRs, ADRs and test evidence

## Repository layout (target; finalize in ADR-0003/0004)
```
apps/web/                  Next.js merchant app, reviewer console, policy studio
services/api/              Onboarding API (cases, sessions, SSE, webhooks ingress, studio API)
services/worker/           Durable workflows + activities (agents, vendor calls)
services/vault/            PII vault + document store (isolated)
packages/policy/           Policy engine + pack loader + simulator (pure, no I/O)
packages/contracts/        OpenAPI, event JSON Schemas, pack JSON Schemas, generated clients
packs/                     Region / industry / segment / integration / policy YAML
evals/                     Golden sets, red-team sets, eval runner
infra/                     IaC for sandbox and prod
tests/e2e/ tests/load/     Playwright journeys, k6 scenarios
docs/                      PRD, standards, ADRs, plan, architecture, security, privacy, runbooks
```

## Commands (fill in as they're built)
`make dev` · `make test` · `make evals` · `make e2e` · `make load` · `make lint` · `make sbom`
