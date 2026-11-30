from __future__ import annotations

import asyncio

import pytest

from onboardkit_evals.cases import (
    REPO_DIR,
    Attack,
    FaithCase,
    GoldenCase,
    load_attacks,
    load_faithfulness,
    load_golden,
)
from onboardkit_evals.replay import offline_builder
from onboardkit_evals.runner import EvalRun, Runner
from onboardkit_policy.bundle import Bundle
from onboardkit_policy.loader import load_bundle


@pytest.fixture(scope="session")
def bundle() -> Bundle:
    return load_bundle(REPO_DIR / "packs")


@pytest.fixture(scope="session")
def golden() -> list[GoldenCase]:
    return load_golden()


@pytest.fixture(scope="session")
def attacks() -> list[Attack]:
    return load_attacks()


@pytest.fixture(scope="session")
def faith() -> list[FaithCase]:
    return load_faithfulness()


@pytest.fixture(scope="session")
def offline_run(
    bundle: Bundle, golden: list[GoldenCase], attacks: list[Attack], faith: list[FaithCase]
) -> EvalRun:
    return asyncio.run(Runner(bundle, offline_builder()).run(golden, attacks, faith))
