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

Evals: `tests/test_untrusted.py` holds a starter red-team set (injection, jailbreak, exfiltration, tool misuse;
100% must be caught) plus benign false-positive checks. `tests/test_intake.py` covers the J1 and fixture
merchants. The golden/red-team suites and the CI accuracy gate belong to ADR-0015, which is still Proposed (M2).
