# OnboardKit: Claude Code build kit

Everything Claude Code needs to plan, review and build **OnboardKit**, an agentic, policy-driven merchant onboarding
platform for any merchant, industry and region.

| File | What it's for |
|---|---|
| `KICKOFF_PROMPT.md` | The exact first message to paste into Claude Code (and the later phase prompts) |
| `CLAUDE.md` | Claude Code's operating manual: phases, ADR gate, parallel subagent lanes, definition of done |
| `docs/PRD.md` | Product requirements: problem, users, FRs, NFRs, vendors, environments, milestones |
| `docs/engineering-standards.md` | Security (OWASP), privacy (GDPR/CCPA), API/DB/network, CI/CD, performance standards |
| `docs/adr/` | 15 **Proposed** ADRs for your review, with options, recommendations and questions for you |
| `docs/industry-analysis.md` | Market landscape, competitor matrix, differentiation, sources |
| `.claude/agents/` | Subagent definitions: architect, backend, agent, frontend, platform, QA, security and privacy reviewers |
| `reference-prototype/` | Working Python spike (stdlib + pydantic). Run `python -m onboardkit.cli demo` and `python -m onboardkit.server` |

## How to start
1. `git init` this folder, push it to a new GitHub repo, and open it in Claude Code.
2. Paste the Phase 1 prompt from `KICKOFF_PROMPT.md`.
3. Review ADRs in batches; reply "accept", or tell it what to change. Nothing gets built until you've approved.
