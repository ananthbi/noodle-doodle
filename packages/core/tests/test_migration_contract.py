"""The initial migration must reproduce the contract DDL (packages/contracts/db/schema.sql)."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

from onboardkit_core.migrations.sqlsplit import split_sql

REPO = Path(__file__).resolve().parents[3]
SCHEMA = REPO / "packages" / "contracts" / "db" / "schema.sql"


def contract_core_section() -> str:
    text = SCHEMA.read_text()
    before_vault = re.split(r"-- #+\n-- VAULT DATABASE", text)[0]
    start = before_vault.index(
        "-- ---------------------------------------------------------------- shared helpers"
    )
    return before_vault[start:]


def _normalise(sql: str) -> list[str]:
    return [re.sub(r"\s+", " ", s).strip() for s in split_sql(sql)]


def migration() -> object:
    return importlib.import_module("onboardkit_core.migrations.versions.0001_initial")


def test_core_ddl_matches_contract() -> None:
    mod = migration()
    assert _normalise(mod.CORE_DDL) == _normalise(contract_core_section())  # type: ignore[attr-defined]


def test_every_tenant_scoped_table_has_forced_rls_and_policy() -> None:
    ddl: str = migration().CORE_DDL  # type: ignore[attr-defined]
    tables = re.findall(
        r"CREATE TABLE (\w+) \((?:(?!\);).)*?tenant_id\s+text\s+NOT NULL", ddl, re.S
    )
    assert {"merchants", "cases", "case_events", "audit_log", "idempotency_keys"} <= set(tables)
    for table in tables:
        assert f"ALTER TABLE {table}" in ddl
        assert re.search(rf"ALTER TABLE {table}\s+FORCE ROW LEVEL SECURITY", ddl), table
        assert re.search(rf"CREATE POLICY tenant_isolation ON {table}\b", ddl), table


def test_seed_and_prerequisites() -> None:
    mod = migration()
    assert "INSERT INTO tenants (id, slug, display_name) VALUES ('ten_default'" in mod.CORE_DDL  # type: ignore[attr-defined]
    assert "set_config('app.tenant_id', 'ten_default', true)" in mod.PRE_DDL  # type: ignore[attr-defined]
    assert "audit_chain_heads" in mod.POST_DDL  # type: ignore[attr-defined]


def test_splitter_handles_dollar_quotes_and_comments() -> None:
    sql = """
    -- a comment; with semicolon
    CREATE FUNCTION f() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'x; y'; END;
    $$;
    /* block ; comment */ SELECT 'it''s; fine'; SELECT "we;ird" FROM t
    """
    parts = split_sql(sql)
    assert len(parts) == 3
    assert parts[0].startswith("CREATE FUNCTION")
    assert parts[0].endswith("$$")
    assert parts[1] == "SELECT 'it''s; fine'"
    assert parts[2] == 'SELECT "we;ird" FROM t'


def test_full_migration_statement_count_is_stable() -> None:
    mod = migration()
    statements = split_sql(mod.CORE_DDL)  # type: ignore[attr-defined]
    assert all(s for s in statements)
    assert sum(1 for s in statements if s.startswith("CREATE TABLE")) == 14


def test_alembic_discovers_the_initial_revision() -> None:
    """Guards against config mistakes that make `upgrade head` a silent no-op."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from onboardkit_core.migrate import alembic_config

    assert [r.revision for r in ScriptDirectory.from_config(alembic_config()).walk_revisions()] == [
        "0001_initial"
    ]
    ini = Config(str(REPO / "packages" / "core" / "alembic.ini"))
    assert ScriptDirectory.from_config(ini).get_current_head() == "0001_initial"
