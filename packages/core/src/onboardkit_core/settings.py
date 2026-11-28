"""Typed settings from the environment (docs/plan/backlog-m0-m1.md, "Env vars")."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

Env = Literal["local", "test", "sandbox", "prod"]
SecretName = Literal["vault_internal_secret", "fetcher_internal_secret", "session_jwt_secret"]
_SECRET_NAMES: tuple[SecretName, ...] = (
    "vault_internal_secret",
    "fetcher_internal_secret",
    "session_jwt_secret",
)

_MIN_SECRET_BYTES = 32
_DEV_VAULT_INTERNAL_SECRET = "dev-vault-internal-secret-change-me-00000000"  # noqa: S105 - dev-only
_DEV_FETCHER_INTERNAL_SECRET = "dev-fetcher-internal-secret-change-me-000000"  # noqa: S105 - dev-only
_DEV_SESSION_SECRET = "dev-session-secret-change-me-00000000000000000"  # noqa: S105 - dev-only default


class Settings(BaseSettings):
    """Process settings. Secrets are `SecretStr` so they never render in reprs or logs."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    #: Required, no default: a missing ENV must never fail open into dev mode (dev OIDC, dev
    #: secret fallbacks, logged magic links). Local runs set ENV=local explicitly.
    env: Env
    #: Set by the Fly runtime. ENV=local|test together with FLY_APP_NAME is refused at startup.
    fly_app_name: str | None = None
    service_name: str = Field(default="api", alias="OTEL_SERVICE_NAME")
    database_url: str = "postgresql+asyncpg://onboardkit_app@localhost:5432/onboardkit"
    #: Connection for platform-admin operations (BYPASSRLS role `onboardkit_platform`).
    #: Defaults to DATABASE_URL when unset (local dev with a single superuser).
    platform_database_url: str | None = None
    redis_url: str = "redis://localhost:6379/0"
    vault_url: str = "http://localhost:8100"
    fetcher_url: str = "http://localhost:8200"
    #: HS256 key for internal tokens whose audience is the vault. Held by api, worker and vault
    #: only (never the fetcher), so a compromised fetcher cannot mint vault tokens.
    vault_internal_secret: SecretStr | None = None
    #: HS256 key for internal tokens whose audience is the fetcher. Held by worker and fetcher.
    #: Optional here because the api never calls the fetcher; the worker requires it at startup.
    fetcher_internal_secret: SecretStr | None = None
    session_jwt_secret: SecretStr | None = None
    oidc_issuer: str = "http://localhost:8000/dev-oidc"
    oidc_audience: str = "onboardkit-api"
    #: Explicit JWKS URL; defaults to `<OIDC_ISSUER>/.well-known/jwks.json`.
    oidc_jwks_url: str | None = None
    vendor_mode: Literal["mock", "sandbox"] = "mock"
    web_origin: str = "http://localhost:3000"
    otel_exporter_otlp_endpoint: str | None = None
    #: DBOS system database. Defaults to `<DATABASE_URL db>_dbos_sys` (DBOS's own default name).
    dbos_system_database_url: str | None = None
    #: Per-principal request budget per minute (anonymous callers: per client address).
    rate_limit_per_minute: int = 600
    #: Per-client-address budget for anonymous POST /v1/sessions (each creates rows and a workflow).
    session_create_per_minute: int = 10
    db_pool_size: int = 10
    db_statement_timeout_ms: int = 5000

    @property
    def is_dev(self) -> bool:
        """local/test: dev JWKS, logged magic links and dev secret defaults are allowed."""
        return self.env in ("local", "test")

    @property
    def trust_fly_client_ip(self) -> bool:
        """On Fly every request arrives via fly-proxy, which sets `Fly-Client-IP`; trust it there
        only (elsewhere it is client-controlled)."""
        return self.fly_app_name is not None

    @property
    def effective_platform_database_url(self) -> str:
        return self.platform_database_url or self.database_url

    @property
    def effective_dbos_system_database_url(self) -> str:
        """Sync URL of the DBOS system DB: DBOS_SYSTEM_DATABASE_URL, else DBOS's default name
        `<app db>_dbos_sys` on the same server (infra creates `onboardkit_dbos_sys`)."""
        if self.dbos_system_database_url:
            return self.dbos_system_database_url.replace("+asyncpg", "", 1)
        url = make_url(self.database_url).set(drivername="postgresql")
        return url.set(database=f"{url.database}_dbos_sys").render_as_string(hide_password=False)

    @property
    def jwks_url(self) -> str:
        return self.oidc_jwks_url or f"{self.oidc_issuer.rstrip('/')}/.well-known/jwks.json"

    @model_validator(mode="after")
    def _secrets(self) -> Settings:
        if self.is_dev and self.fly_app_name:
            msg = f"ENV={self.env} is not allowed on Fly (FLY_APP_NAME is set)"
            raise ValueError(msg)
        if self.is_dev:
            if self.vault_internal_secret is None:
                self.vault_internal_secret = SecretStr(_DEV_VAULT_INTERNAL_SECRET)
            if self.fetcher_internal_secret is None:
                self.fetcher_internal_secret = SecretStr(_DEV_FETCHER_INTERNAL_SECRET)
            if self.session_jwt_secret is None:
                self.session_jwt_secret = SecretStr(_DEV_SESSION_SECRET)
            return self
        dev_defaults = {
            _DEV_VAULT_INTERNAL_SECRET,
            _DEV_FETCHER_INTERNAL_SECRET,
            _DEV_SESSION_SECRET,
        }
        present: list[str] = []
        for name in _SECRET_NAMES:
            value: SecretStr | None = getattr(self, name)
            if value is None and name == "fetcher_internal_secret":
                continue  # only the worker needs it; `secret()` fails fast there
            if value is None or len(value.get_secret_value().encode()) < _MIN_SECRET_BYTES:
                msg = f"{name.upper()} must be set (>= {_MIN_SECRET_BYTES} bytes) in env={self.env}"
                raise ValueError(msg)
            if value.get_secret_value() in dev_defaults:
                msg = f"{name.upper()} must not use the dev default in env={self.env}"
                raise ValueError(msg)
            present.append(value.get_secret_value())
        if len(set(present)) != len(present):
            msg = (
                "VAULT_INTERNAL_SECRET, FETCHER_INTERNAL_SECRET and SESSION_JWT_SECRET must differ"
            )
            raise ValueError(msg)
        return self

    def secret(self, name: SecretName) -> str:
        value: SecretStr | None = getattr(self, name)
        if value is None:
            msg = f"{name.upper()} is not configured for this service"
            raise RuntimeError(msg)
        return value.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
