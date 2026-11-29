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


VAULT_KEYS = {"VAULT_API_SECRET", "VAULT_WORKER_SECRET"}


def test_fetcher_never_receives_the_vault_key() -> None:
    fetcher = _compose_env("fetcher")
    assert "FETCHER_INTERNAL_SECRET" in fetcher
    assert not VAULT_KEYS & set(fetcher)
    assert "INTERNAL_SERVICE_SECRET" not in fetcher
    vault = _compose_env("vault")
    assert set(vault) >= VAULT_KEYS
    assert vault["VAULT_API_SECRET"] != vault["VAULT_WORKER_SECRET"]
    assert "FETCHER_INTERNAL_SECRET" not in vault
    readme = (ROOT / "infra" / "README.md").read_text()
    fetcher_line = next(ln for ln in readme.splitlines() if '"$PREFIX-fetcher" ' in ln)
    assert not any(k in fetcher_line for k in VAULT_KEYS)


def test_api_and_worker_each_hold_only_their_own_vault_key() -> None:
    """Threat model T-V1: per-caller vault keys, so neither can mint a token as the other."""
    api, worker, vault = _compose_env("api"), _compose_env("worker"), _compose_env("vault")
    assert "FETCHER_INTERNAL_SECRET" not in api
    assert "VAULT_WORKER_SECRET" not in api
    assert api["VAULT_API_SECRET"] == vault["VAULT_API_SECRET"]
    assert "VAULT_API_SECRET" not in worker
    assert {"VAULT_WORKER_SECRET", "FETCHER_INTERNAL_SECRET"} <= set(worker)
    assert worker["VAULT_WORKER_SECRET"] == vault["VAULT_WORKER_SECRET"]
    assert worker["VAULT_WORKER_SECRET"] != worker["FETCHER_INTERNAL_SECRET"]
    readme = (ROOT / "infra" / "README.md").read_text()
    line = {
        app: next(ln for ln in readme.splitlines() if f'"$PREFIX-{app}" ' in ln)
        for app in ("api", "worker", "vault")
    }
    assert "VAULT_API_SECRET" in line["api"]
    assert "VAULT_WORKER_SECRET" not in line["api"]
    assert "VAULT_WORKER_SECRET" in line["worker"]
    assert "VAULT_API_SECRET" not in line["worker"]
    assert all(k in line["vault"] for k in VAULT_KEYS)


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
