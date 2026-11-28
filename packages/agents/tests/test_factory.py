from __future__ import annotations

import pytest

from onboardkit_agents.knowledge import IntakeKnowledge
from onboardkit_agents.llm import AnthropicProvider, LLMFactory, OfflineProvider


def test_default_is_offline(monkeypatch: pytest.MonkeyPatch, knowledge: IntakeKnowledge) -> None:
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    f = LLMFactory.from_env()
    assert f.kind == "offline"
    assert isinstance(f.build(knowledge), OfflineProvider)


def test_anthropic_with_key(monkeypatch: pytest.MonkeyPatch, knowledge: IntakeKnowledge) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    provider = LLMFactory.from_env().build(knowledge)
    assert isinstance(provider, AnthropicProvider)
    assert provider.model == "claude-haiku-5-5"


def test_anthropic_without_key_degrades_only_in_dev(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ENV", "test")
    assert LLMFactory.from_env().kind == "offline"
    monkeypatch.setenv("ENV", "prod")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        LLMFactory.from_env()


def test_unknown_provider_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "gpt")
    with pytest.raises(RuntimeError, match="unknown LLM_PROVIDER"):
        LLMFactory.from_env()
