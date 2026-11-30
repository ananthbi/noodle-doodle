"""ids, tenancy, settings, logging redaction, case-event payload guard."""

from __future__ import annotations

import json

import pytest
import structlog

from onboardkit_core.case_events import (
    CaseEventPayloadError,
    CaseEventRecord,
    notification,
    validate_payload,
)
from onboardkit_core.constants import case_channel, workflow_id_for_case
from onboardkit_core.ids import is_valid_id, new_id
from onboardkit_core.log import REDACTED, allowlist_processor
from onboardkit_core.settings import Settings
from onboardkit_core.tenancy import (
    TenantContextError,
    current_tenant_id,
    current_tenant_id_or_none,
    tenant_context,
)


@pytest.mark.parametrize(
    "prefix",
    [
        "case",
        "mrc",
        "evt",
        "tok",
        "msg",
        "dec",
        "pay",
        "rvw",
        "asg",
        "adc",
        "apl",
        "aps",
        "sig",
        "rsm",
    ],
)
def test_new_ids_are_valid_uuid7(prefix: str) -> None:
    value = new_id(prefix)  # type: ignore[arg-type]
    assert value.startswith(f"{prefix}_")
    assert is_valid_id(prefix, value)  # type: ignore[arg-type]
    assert value == value.lower()


def test_tenant_ids() -> None:
    assert is_valid_id("ten", "ten_default")
    assert is_valid_id("ten", new_id("ten"))
    assert not is_valid_id("ten", "ten_other")
    assert not is_valid_id("case", new_id("mrc"))


def test_tenant_context_binds_and_resets() -> None:
    assert current_tenant_id_or_none() is None
    with pytest.raises(TenantContextError):
        current_tenant_id()
    with tenant_context("ten_default"):
        assert current_tenant_id() == "ten_default"
    assert current_tenant_id_or_none() is None
    with pytest.raises(TenantContextError), tenant_context("ten_x' OR 1=1"):
        pass


def test_settings_dev_defaults_and_prod_guard() -> None:
    s = Settings(env="test")
    assert s.secret("session_jwt_secret")
    assert s.effective_platform_database_url == s.database_url
    assert s.jwks_url.endswith("/dev-oidc/.well-known/jwks.json")
    dbos = Settings(env="test", database_url="postgresql+asyncpg://u:pw@db:5432/onboardkit")
    assert (
        dbos.effective_dbos_system_database_url == "postgresql://u:pw@db:5432/onboardkit_dbos_sys"
    )
    with pytest.raises(ValueError, match="SESSION_JWT_SECRET"):
        Settings(env="prod")
    for dev_default in (
        {"vault_api_secret": "dev-vault-api-secret-change-me-000000000000"},
        {"vault_worker_secret": "dev-vault-worker-secret-change-me-0000000000"},
    ):
        with pytest.raises(ValueError, match="dev default"):
            Settings(env="sandbox", session_jwt_secret="x" * 40, **dev_default)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="VAULT_WORKER_SECRET must be set"):
        Settings(env="sandbox", session_jwt_secret="x" * 40, vault_worker_secret="short")  # type: ignore[arg-type]
    ok = Settings(
        env="prod",
        vault_api_secret="a" * 40,  # type: ignore[arg-type]
        session_jwt_secret="b" * 40,  # type: ignore[arg-type]
    )
    assert "a" * 40 not in repr(ok)
    assert ok.secret("vault_api_secret") == "a" * 40
    # The api holds neither the worker's vault key nor a fetcher key; asking fails fast.
    with pytest.raises(RuntimeError, match="FETCHER_INTERNAL_SECRET"):
        ok.secret("fetcher_internal_secret")
    with pytest.raises(RuntimeError, match="VAULT_WORKER_SECRET"):
        ok.secret("vault_worker_secret")


def test_settings_internal_keys_must_be_distinct() -> None:
    with pytest.raises(ValueError, match="must differ"):
        Settings(
            env="prod",
            vault_api_secret="a" * 40,  # type: ignore[arg-type]
            fetcher_internal_secret="a" * 40,  # type: ignore[arg-type]
            session_jwt_secret="b" * 40,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="must differ"):
        Settings(
            env="prod",
            vault_api_secret="a" * 40,  # type: ignore[arg-type]
            vault_worker_secret="a" * 40,  # type: ignore[arg-type]
            session_jwt_secret="b" * 40,  # type: ignore[arg-type]
        )
    dev = Settings(env="test")
    dev_keys = {
        dev.secret("vault_api_secret"),
        dev.secret("vault_worker_secret"),
        dev.secret("fetcher_internal_secret"),
        dev.secret("session_jwt_secret"),
    }
    assert len(dev_keys) == 4


def test_settings_env_is_required_and_dev_refused_on_fly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENV", raising=False)
    with pytest.raises(ValueError, match="env"):
        Settings()
    with pytest.raises(ValueError, match="not allowed on Fly"):
        Settings(env="local", fly_app_name="onboardkit-sandbox-api")
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("FLY_APP_NAME", "onboardkit-sandbox-api")
    with pytest.raises(ValueError, match="not allowed on Fly"):
        Settings()


def test_log_allowlist_redacts_unknown_fields() -> None:
    proc = allowlist_processor()
    out = proc(
        None, "info", {"event": "x", "case_id": "case_1", "text": "my SSN is 123", "email": "a@b"}
    )
    assert isinstance(out, dict)
    assert out["case_id"] == "case_1"
    assert out["text"] == REDACTED
    assert out["email"] == REDACTED
    long = proc(None, "info", {"event": "y" * 1000})
    assert isinstance(long, dict)
    assert len(long["event"]) < 300


def test_logging_pipeline_end_to_end(capsys: pytest.CaptureFixture[str]) -> None:
    from onboardkit_core.log import configure_logging, get_logger

    configure_logging("test", "test")
    get_logger("t").info("message.accepted", case_id="case_1", body="secret free text")
    line = capsys.readouterr().out.strip().splitlines()[-1]
    data = json.loads(line)
    assert data["body"] == REDACTED
    assert "secret free text" not in line
    structlog.reset_defaults()


def test_case_event_payload_guard() -> None:
    validate_payload("profile.drafted", {"profile_revision": 1, "channels": ["social"]})
    with pytest.raises(CaseEventPayloadError):
        validate_payload("agent.message", {"message_id": "msg_1", "text": "hello"})
    with pytest.raises(CaseEventPayloadError):
        validate_payload("x.y", {"nested": [{"email": "a@b"}]})
    with pytest.raises(CaseEventPayloadError):
        validate_payload("Bad Type", {})


def test_notification_and_names() -> None:
    from datetime import UTC, datetime

    rec = CaseEventRecord("ten_default", "case_1", 7, "evt_1", "case.live", {}, datetime.now(UTC))
    assert json.loads(notification(rec)) == {"case_id": "case_1", "seq": 7}
    assert case_channel("case_1") == "case:case_1"
    assert workflow_id_for_case("case_1") == "onboarding:case_1"
