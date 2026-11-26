# Kickoff prompt for Claude Code

Paste this as your first message in Claude Code, from the root of this folder after `git init`:

---

You're the lead engineer on OnboardKit. Start by reading CLAUDE.md and following it exactly.

This session is **Phase 1 only**:
1. Read CLAUDE.md, docs/PRD.md, docs/engineering-standards.md, docs/industry-analysis.md, every file in docs/adr/,
   and run the reference prototype demo (`cd reference-prototype && python -m onboardkit.cli demo`).
2. Write docs/plan/questions.md with anything blocking or ambiguous.
3. Tighten the Proposed ADRs where they have gaps. Don't change a recommendation without telling me why.
4. Then walk me through ADRs 0001–0003 only: for each, a 5-line summary, your recommendation, what changes if I pick
   the alternative, and the cost impact. Stop and wait for my decision before moving to the next batch.

Do not write any implementation code in this session. Use plan mode.

---

## Later sessions (after ADR approval)

**Phase 2:** "ADRs 0001–0011 are accepted. Follow CLAUDE.md Phase 2: write docs/plan/backlog.md with epics, stories,
≤1-day tasks, priorities, dependencies, owner subagents, the critical path and parallel lanes. Present it for my sign-off."

**Phase 3:** "Backlog approved. Execute milestone M0, then M1, per CLAUDE.md Phase 3. Merge contracts first, then run
lanes in parallel using the subagents in .claude/agents with git worktrees. Stop at the end of each milestone with a
milestone report."
