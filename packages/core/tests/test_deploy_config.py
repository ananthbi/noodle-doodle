"""Guards on deployment config that unit tests can check statically (security review findings)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _compose_env(service: str) -> dict[str, Any]:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    env: dict[str, Any] = compose["services"][service]["environment"]
    return env


def test_fetcher_never_receives_the_vault_key() -> None:
    fetcher = _compose_env("fetcher")
    assert "FETCHER_INTERNAL_SECRET" in fetcher
    assert "VAULT_INTERNAL_SECRET" not in fetcher
    assert "INTERNAL_SERVICE_SECRET" not in fetcher
    vault = _compose_env("vault")
    assert "VAULT_INTERNAL_SECRET" in vault
    assert "FETCHER_INTERNAL_SECRET" not in vault
    api = _compose_env("api")
    assert "FETCHER_INTERNAL_SECRET" not in api
    worker = _compose_env("worker")
    assert {"VAULT_INTERNAL_SECRET", "FETCHER_INTERNAL_SECRET"} <= set(worker)
    assert worker["VAULT_INTERNAL_SECRET"] != worker["FETCHER_INTERNAL_SECRET"]
    readme = (ROOT / "infra" / "README.md").read_text()
    fetcher_line = next(ln for ln in readme.splitlines() if '"$PREFIX-fetcher" ' in ln)
    assert "VAULT_INTERNAL_SECRET" not in fetcher_line


@pytest.mark.parametrize("app", ["api", "worker", "vault", "fetcher"])
def test_fly_configs_never_default_to_a_dev_env(app: str) -> None:
    cfg = tomllib.loads((ROOT / "infra" / "fly" / f"{app}.toml").read_text())
    assert cfg["env"].get("ENV") in ("sandbox", "prod")


def test_prod_deploy_accepts_only_main_signed_images() -> None:
    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()
    assert re.search(r'if \[ "\$DEPLOY_ENV" = "prod" \]; then refs=\'main\'', text)
    assert "refs/heads/${refs}$" in text
    assert 'refs/heads/(main|sandbox)$"' not in text
    assert "git merge-base --is-ancestor" in text
