# Reference prototype (throwaway spike)

An executable spec of OnboardKit's core behaviors, built with only the Python standard library + pydantic + PyYAML.
**Not production code.** Claude Code should reuse its behaviors, pack schemas, fixtures and journeys, not its structure.

What it demonstrates:
- Composable packs (`packs/`): 3 regions, 8 industries + `_unknown` fallback, 3 segments, integration catalog, global policy
- Deterministic policy engine (`onboardkit/policy.py`): "the model proposes, the policy decides"
- Intake, verify, integrate and activation agents; orchestrator state machine; reviewer workflow
- Prompt-injection detection on untrusted web content → forced review
- PII tokenization/redaction; hash-chained audit log
- Policy studio simulator (`proposals/add_canada.yaml`, `proposals/loosen_auto_approve.yaml`)
- Offline LLM provider (deterministic) and an Anthropic provider behind the same interface
- Single-page UI: merchant chat, reviewer copilot, policy studio, funnel

Run:
```
python -m onboardkit.cli validate
python -m onboardkit.cli demo
python -m onboardkit.cli simulate proposals/add_canada.yaml
python -m onboardkit.server   # http://127.0.0.1:8000
```

Known gaps (intentional for a spike): no tests/evals suite, mocked vendors, in-memory vault, no auth,
stdlib HTTP server. All are addressed by the PRD, standards and ADRs.
