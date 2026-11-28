"""The vault migration must produce exactly the contract DDL (packages/contracts/db/schema.sql)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from onboardkit_vault.db import metadata
from onboardkit_vault.migrate import alembic_config, migration_url, split_sql

ROOT = Path(__file__).resolve().parents[3]
VAULT_DIR = ROOT / "services" / "vault"
CONTRACT = ROOT / "packages" / "contracts" / "db" / "schema.sql"
MIGRATION = (
    VAULT_DIR / "src" / "onboardkit_vault" / "migrations" / "versions" / "0001_vault_initial.py"
)


def _contract_vault_statements() -> list[str]:
    text = CONTRACT.read_text()
    vault = text[text.index("-- VAULT DATABASE") :]
    return split_sql(vault)


def _migration_module() -> object:
    spec = importlib.util.spec_from_file_location("vault_0001", MIGRATION)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_ddl_matches_contract() -> None:
    contract = _contract_vault_statements()
    module = _migration_module()
    ddl = split_sql(module.DDL)  # type: ignore[attr-defined]
    contract_ddl = [s for s in contract if not s.startswith("GRANT")]
    assert ddl == contract_ddl
    grants = " ".join(split_sql(module.GRANTS))  # type: ignore[attr-defined]
    contract_grants = [s for s in contract if s.startswith("GRANT")]
    assert len(contract_grants) == 2
    for grant in contract_grants:  # same grants, wrapped in an IF EXISTS (role) block
        assert f"{grant};" in grants


def test_metadata_tables_match_contract_tables() -> None:
    created = {s.split()[2] for s in _contract_vault_statements() if s.startswith("CREATE TABLE")}
    assert created == set(metadata.tables)
    for stmt in (s for s in _contract_vault_statements() if s.startswith("CREATE TABLE")):
        table = metadata.tables[stmt.split()[2]]
        for column in table.columns:
            assert f" {column.name} " in stmt, (table.name, column.name)


def test_alembic_finds_exactly_one_head() -> None:
    from_ini = ScriptDirectory.from_config(Config(str(VAULT_DIR / "alembic.ini")))
    assert from_ini.get_heads() == ["0001_vault_initial"]
    assert ScriptDirectory.from_config(alembic_config()).get_heads() == ["0001_vault_initial"]


def test_split_sql_handles_dollar_quotes_and_comments() -> None:
    script = "SELECT 1; -- c;\nCREATE FUNCTION f() AS $$ BEGIN x; END; $$;\nSELECT 2"
    assert split_sql(script) == [
        "SELECT 1",
        "CREATE FUNCTION f() AS $$ BEGIN x; END; $$",
        "SELECT 2",
    ]


def test_migration_url_prefers_owner_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIGRATIONS_VAULT_DATABASE_URL", raising=False)
    monkeypatch.delenv("VAULT_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="VAULT_DATABASE_URL"):
        migration_url()
    monkeypatch.setenv("VAULT_DATABASE_URL", "postgresql+asyncpg://app@db/v")
    assert migration_url() == "postgresql+asyncpg://app@db/v"
    monkeypatch.setenv("MIGRATIONS_VAULT_DATABASE_URL", "postgresql+asyncpg://owner@db/v")
    assert migration_url() == "postgresql+asyncpg://owner@db/v"


def test_cli_rejects_unknown_command() -> None:
    from onboardkit_vault.__main__ import main

    with pytest.raises(SystemExit, match="unknown command"):
        main(["explode"])
