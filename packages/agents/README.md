# onboardkit-agents

LLM providers, the intake agent, the injection tripwire, integration ranking and template-only copy. The trust
model (PRD §9, ADR-0001) is enforced structurally:

- **The model proposes, the policy decides.** The only schemas a model fills are `ProfileExtraction` (business
  facts) and, via post-validation, `ProfileDraft`. Neither has a decision, tier, score, limit or approval field, and
  `tests/test_schema_guard.py` fails the build if one appears. The model's only "tool" is `record_output`, whose
  input schema *is* that output schema. Nothing a model returns can change decisions, limits, money or policy.
- **Untrusted content is data.** Web pages and merchant text are escaped, control-stripped, size-capped
  (`fence_untrusted`, 8,000 chars per page; 6,000 for merchant text) and rendered inside fences they can't close.
  `scan_injection` turns heuristic hits into `prompt_injection_suspected` signals (`source = web:<host>` or
  `merchant_message`). Those signals are escalation-only, because the pack lists them as force-review.
- **No PII to the model.** `redact_pii` replaces emails, phone numbers, SSN/EIN/SIN, card numbers, dates of birth
  and long digit strings with `[redacted:<kind>]` before any provider call. The offline provider sees the same
  redacted input.
- **Validate, never guess.** `AnthropicProvider` validates the tool input against the exact JSON Schema it sent
  (jsonschema) and then the pydantic model (`extra="forbid"`). If validation fails, or the call times out, comes
  back truncated, has no tool call, or hits the budget or rate limit, it uses the deterministic `OfflineProvider`.
- **Budgets.** `InMemoryBudgetLedger` (per session: tokens and USD) and `SlidingWindowRateLimiter` (per merchant)
  gate each call before it is made. Both are in-memory, one process only; the Redis versions are follow-ups.
- **Tracing.** Every call emits one `AgentTrace` (provider, model, tokens incl. cache read/write, cost, latency,
  validation result, fallback reason) to structlog + an OTel span. A trace never holds prompt or output text. The
  worker also writes the trace metadata into the hash-chained audit entry for `profile.drafted`.
- **Copy.** Decision copy comes from pack `decision_templates` (the worker uses `onboardkit_policy.templates`).
  Assistant status messages come from the fixed `AGENT_COPY` table. Placeholders must be declared bare names.

`OfflineProvider` ports the prototype's keyword heuristics (`reference-prototype/onboardkit/providers/llm.py`).
Keywords come from the composed bundle (`IntakeKnowledge.from_bundle`), so a new industry pack teaches it new words.
`AnthropicProvider` uses `ANTHROPIC_MODEL` (default `claude-haiku-5-5`), puts `cache_control` on the system prompt,
caps output at 1,024 tokens and uses a 20 s timeout with 1 SDK retry.

**Reviewer summary (M2, P1).** `ReviewerSummaryAgent(llm).run(evidence) -> ReviewerSummary` is what the worker's
`ReviewerSummarizer` port calls when a review item opens. Input is `ReviewEvidence`, a projection of the OpenAPI
`ReviewCaseEvidence` with categorical facts and codes only (`ReviewEvidence.from_pack` drops names, descriptions,
URLs, untrusted excerpts and vendor ids; every string field is an enum or a no-spaces code pattern, so PII cannot
be represented). The model fills `SummaryDraft` (claims with `(ref, attribute, value)` facts); every claim is
checked by `faithfulness.py` and unfaithful or advice-giving claims are dropped and counted (`dropped_claims`). If
none survive, or the call fails, the deterministic `summary_offline` summary is served. The summary never
recommends an outcome, and never a decline on an injection signal alone (ADR-0001). The worker assigns `id` and
`generated_at`; the rest matches the OpenAPI `ReviewerSummary` (tested).

Evals: the ADR-0015 suites and CI gates live in `evals/` (golden set, red-team set, summary faithfulness; see
`evals/README.md`). `tests/test_untrusted.py` keeps a fast red-team and benign false-positive unit set;
`tests/test_faithfulness.py` holds negative controls that prove the faithfulness scorer catches bad summaries.
