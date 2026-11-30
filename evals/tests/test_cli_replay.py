"""CLI exit codes and the Anthropic record/replay path (no network)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import anthropic
import pytest
from anthropic.types import Message
from onboardkit_evals.cli import main
from onboardkit_evals.replay import RecordingStore, ReplayStats, anthropic_builder

from onboardkit_agents import IntakeAgent
from onboardkit_agents.knowledge import IntakeKnowledge
from onboardkit_agents.llm import CallContext
from onboardkit_agents.tracing import CollectingTraceSink
from onboardkit_policy.bundle import Bundle


def test_cli_offline_run_writes_report(tmp_path: Path) -> None:
    assert main(["run", "--out", str(tmp_path), "--github"]) == 0
    report = json.loads((tmp_path / "report.json").read_text("utf-8"))
    assert report["passed"] is True
    assert {g["name"] for g in report["gates"]} >= {
        "false_auto_approvals",
        "industry_accuracy",
        "injection_neutralization",
        "summary_faithfulness",
    }
    assert report["meta"]["expectation_drift"] == []
    assert "Agent evals (ADR-0015): PASS" in (tmp_path / "summary.md").read_text("utf-8")


def test_cli_anthropic_replay_without_recordings_falls_back(tmp_path: Path) -> None:
    rec = tmp_path / "rec"
    rec.mkdir()
    code = main(
        ["--provider", "anthropic", "--recordings", str(rec), "--out", str(tmp_path / "out")]
    )
    report = json.loads((tmp_path / "out" / "report.json").read_text("utf-8"))
    assert code == 0
    assert report["meta"]["replay"]["replayed"] == 0
    assert report["meta"]["replay"]["missing"] > 0
    assert report["metrics"]["llm_fallbacks"]["provider_error"] > 0


def test_cli_live_needs_a_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["--provider", "anthropic", "--live", "--out", str(tmp_path)]) == 2
    assert main(["--record", "--out", str(tmp_path)]) == 2


def test_cli_regen_check_reports_no_drift() -> None:
    assert main(["regen", "--check"]) == 0


GOOD = {
    "business_name": "Maya's Slow Burn",
    "description": "Hand-poured soy candles.",
    "industry_id": "retail_goods",
    "industry_confidence": 0.95,
    "segment": "sole_prop",
    "country": "US",
    "channels": ["social"],
    "web_url": None,
    "expected_monthly_volume_minor": None,
}


class FakeLive:
    """Stands in for the real SDK client in --live --record mode."""

    def __init__(self) -> None:
        self.messages = self
        self.calls = 0

    async def create(self, **kwargs: Any) -> Message:
        self.calls += 1
        return Message.model_validate(
            {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": kwargs["model"],
                "content": [
                    {"type": "tool_use", "id": "tu_1", "name": "record_output", "input": GOOD}
                ],
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 800, "output_tokens": 90},
            }
        )


def _intake(bundle: Bundle, rec: Path, live: FakeLive | None, stats: ReplayStats) -> str:
    build, _ = anthropic_builder(
        recordings=rec,
        stats=stats,
        model="claude-haiku-5-5",
        api_key=None,
        record=live is not None,
        max_cost_usd=1.0,
    )
    knowledge = IntakeKnowledge.from_bundle(bundle)
    sink = CollectingTraceSink()
    provider = build(knowledge, sink)
    if live is not None:  # inject the fake live client behind the replay layer
        client = provider._client  # type: ignore[attr-defined]
        client.messages._live = cast(anthropic.AsyncAnthropic, live)
    agent = IntakeAgent(provider, knowledge, traces=sink)
    ctx = CallContext(step="intake", session_id="case_rec", rate_key="case_rec")
    result = asyncio.run(agent.run("I make soy candles. Just me, Austin, Texas.", [], ctx=ctx))
    return result.provider


def test_record_then_replay(bundle: Bundle, tmp_path: Path) -> None:
    live = FakeLive()
    stats = ReplayStats()
    assert _intake(bundle, tmp_path, live, stats) == "anthropic"
    assert (live.calls, stats.recorded, len(list(tmp_path.glob("*.json")))) == (1, 1, 1)
    replay_stats = ReplayStats()
    assert _intake(bundle, tmp_path, None, replay_stats) == "anthropic"
    assert (replay_stats.replayed, replay_stats.missing) == (1, 0)
    [path] = tmp_path.glob("*.json")
    body = json.loads(path.read_text("utf-8"))
    assert RecordingStore(tmp_path).get(body["key"]) is not None
