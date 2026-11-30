"""Core migrations must reproduce the contract DDL (packages/contracts/db/schema.sql).

0001_initial = the CORE section up to the M2 marker; 0002_review_appeals = from the marker to VAULT.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

from onboardkit_core.migrations.sqlsplit import split_sql

REPO = Path(__file__).resolve().parents[3]
SCHEMA = REPO / "packages" / "contracts" / "db" / "schema.sql"
M2_MARKER = (
    "-- ---------------------------------------------------------------- "
    "M2 review and appeals (0002_review_appeals)"
)
M2_TABLES = {
    "policy_bundles",
    "case_signals",
    "appeals",
    "appeal_statements",
    "review_queue",
    "review_assignments",
    "review_summaries",
    "analyst_decisions",
}


def _core_text() -> str:
    return re.split(r"-- #+\n-- VAULT DATABASE", SCHEMA.read_text())[0]


def contract_core_section() -> str:
    core = _core_text()
    start = core.index(
        "-- ---------------------------------------------------------------- shared helpers"
    )
    return core[start : core.index(M2_MARKER)]


def contract_m2_section() -> str:
    core = _core_text()
    return core[core.index(M2_MARKER) :]


def _normalise(sql: str) -> list[str]:
    return [re.sub(r"\s+", " ", s).strip() for s in split_sql(sql)]


def migration() -> object:
    return importlib.import_module("onboardkit_core.migrations.versions.0001_initial")


def migration_m2() -> object:
    return importlib.import_module("onboardkit_core.migrations.versions.0002_review_appeals")


def test_core_ddl_matches_contract() -> None:
    mod = migration()
    assert _normalise(mod.CORE_DDL) == _normalise(contract_core_section())  # type: ignore[attr-defined]


def test_m2_ddl_matches_contract() -> None:
    mod = migration_m2()
    assert _normalise(mod.M2_DDL) == _normalise(contract_m2_section())  # type: ignore[attr-defined]


def _tenant_scoped_tables(ddl: str) -> list[str]:
    pattern = r"CREATE TABLE (\w+) \((?:(?!\);).)*?tenant_id\s+text\s+NOT NULL"
    return re.findall(pattern, ddl, re.S)


def _ddl(name: str) -> str:
    if name == "0001":
        return str(migration().CORE_DDL)  # type: ignore[attr-defined]
    return str(migration_m2().M2_DDL)  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("0001", {"merchants", "cases", "case_events", "audit_log", "idempotency_keys"}),
        ("0002", M2_TABLES),
    ],
)
def test_every_tenant_scoped_table_has_forced_rls_and_policy(name: str, expected: set[str]) -> None:
    ddl = _ddl(name)
    tables = _tenant_scoped_tables(ddl)
    assert expected <= set(tables)
    for table in tables:
        assert f"ALTER TABLE {table}" in ddl
        assert re.search(rf"ALTER TABLE {table}\s+FORCE ROW LEVEL SECURITY", ddl), table
        assert re.search(rf"CREATE POLICY tenant_isolation ON {table}\b", ddl), table


def test_m2_append_only_tables_have_triggers_and_no_update_grant() -> None:
    ddl: str = migration_m2().M2_DDL  # type: ignore[attr-defined]
    for table in M2_TABLES - {"review_queue"}:
        assert f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table}" in ddl
    grants = [s for s in _normalise(ddl) if s.startswith("GRANT")]
    updatable = [g for g in grants if "UPDATE" in g]
    assert updatable == ["GRANT SELECT, INSERT, UPDATE ON review_queue TO onboardkit_app"]


def test_m2_staff_identities_cannot_hold_email_addresses() -> None:
    ddl: str = migration_m2().M2_DDL  # type: ignore[attr-defined]
    for column in ("assignee_sub", "actor_sub", "analyst_sub"):
        for check in re.findall(rf"{column}\s+text[^\n]*", ddl):
            assert "[A-Za-z0-9|._:-]" in check, check
            assert "@" not in check, check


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
    m2 = split_sql(migration_m2().M2_DDL)  # type: ignore[attr-defined]
    assert sum(1 for s in m2 if s.startswith("CREATE TABLE")) == len(M2_TABLES)


def test_alembic_discovers_the_revision_chain() -> None:
    """Guards against config mistakes that make `upgrade head` a silent no-op."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from onboardkit_core.migrate import alembic_config

    assert [r.revision for r in ScriptDirectory.from_config(alembic_config()).walk_revisions()] == [
        "0002_review_appeals",
        "0001_initial",
    ]
    ini = Config(str(REPO / "packages" / "core" / "alembic.ini"))
    assert ScriptDirectory.from_config(ini).get_current_head() == "0002_review_appeals"
