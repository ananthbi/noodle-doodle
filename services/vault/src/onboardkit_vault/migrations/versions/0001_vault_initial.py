# ruff: noqa: E501 - the DDL is a verbatim copy of the contract (compared by a test)
"""Vault DB initial schema: matches the VAULT DATABASE section of packages/contracts/db/schema.sql.

Revision ID: 0001_vault_initial
Revises:
Create Date: 2026-11-27

DDL is copied verbatim from the contract; tests/test_migration_contract.py fails on drift.
GRANTs are wrapped so the migration also runs where infra has not created the runtime role yet.
"""

from __future__ import annotations

from alembic import op

from onboardkit_vault.migrate import split_sql

revision = "0001_vault_initial"
down_revision = None
branch_labels = None
depends_on = None

DDL = r"""
CREATE FUNCTION vault_forbid_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'table % is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END;
$$;

CREATE TABLE tenant_keys (
  tenant_id   text        NOT NULL
              CHECK (tenant_id ~ '^ten_(default|[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$'),
  key_version integer     NOT NULL CHECK (key_version >= 1),
  kek_id      text        NOT NULL,     -- 'dev-local' or the KMS key id/version that wrapped this key
  wrapped_key bytea,                    -- NULL once shredded
  status      text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired', 'shredded')),
  created_at  timestamptz NOT NULL DEFAULT now(),
  shredded_at timestamptz,
  PRIMARY KEY (tenant_id, key_version),
  CHECK ((status = 'shredded') = (wrapped_key IS NULL)),
  CHECK ((status = 'shredded') = (shredded_at IS NOT NULL))
);
CREATE UNIQUE INDEX tenant_keys_one_active_idx ON tenant_keys (tenant_id) WHERE status = 'active';

CREATE TABLE subject_keys (
  tenant_id          text        NOT NULL,
  subject_id         text        NOT NULL
                     CHECK (subject_id ~ '^mrc_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_key_version integer     NOT NULL,
  wrapped_key        bytea,                 -- data key wrapped by the tenant key; NULL once shredded
  status             text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'shredded')),
  created_at         timestamptz NOT NULL DEFAULT now(),
  shredded_at        timestamptz,
  PRIMARY KEY (tenant_id, subject_id),
  FOREIGN KEY (tenant_id, tenant_key_version) REFERENCES tenant_keys (tenant_id, key_version),
  CHECK ((status = 'shredded') = (wrapped_key IS NULL)),
  CHECK ((status = 'shredded') = (shredded_at IS NOT NULL))
);

CREATE TABLE secrets (
  token      text        PRIMARY KEY
             CHECK (token ~ '^tok_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id  text        NOT NULL,
  subject_id text        NOT NULL,
  field      text        NOT NULL CHECK (field ~ '^[a-z][a-z0-9_]{1,63}$'),  -- e.g. email, legal_name, date_of_birth, tax_id
  ciphertext bytea       NOT NULL,       -- AES-256-GCM ciphertext || 16-byte tag
  nonce      bytea       NOT NULL CHECK (octet_length(nonce) = 12),
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, subject_id) REFERENCES subject_keys (tenant_id, subject_id)
);
CREATE INDEX secrets_subject_idx ON secrets (tenant_id, subject_id);

-- Every reveal, forward and shred attempt (allowed or denied), hash-chained per tenant with the same
-- algorithm as core audit_log. Never stores plaintext or ciphertext.
CREATE TABLE reveal_audit (
  tenant_id      text        NOT NULL,
  seq            bigint      NOT NULL CHECK (seq >= 1),
  occurred_at    timestamptz NOT NULL,
  operation      text        NOT NULL CHECK (operation IN ('reveal', 'forward', 'shred_subject', 'shred_tenant')),
  token          text,
  subject_id     text,
  field          text,
  purpose        text        NOT NULL CHECK (purpose ~ '^[a-z][a-z0-9_]{1,63}$'),   -- from the purpose allowlist
  vendor         text,                                                              -- forward only
  caller_service text        NOT NULL CHECK (caller_service IN ('api', 'worker')),  -- internal JWT `sub`
  outcome        text        NOT NULL CHECK (outcome IN ('allowed', 'denied', 'shredded', 'not_found')),
  prev_hash      bytea       NOT NULL CHECK (octet_length(prev_hash) = 32),
  hash           bytea       NOT NULL UNIQUE CHECK (octet_length(hash) = 32),
  PRIMARY KEY (tenant_id, seq)
);
CREATE TRIGGER reveal_audit_append_only BEFORE UPDATE OR DELETE ON reveal_audit
  FOR EACH ROW EXECUTE FUNCTION vault_forbid_mutation();

CREATE TABLE reveal_audit_heads (
  tenant_id  text        PRIMARY KEY,
  seq        bigint      NOT NULL CHECK (seq >= 0),
  hash       bytea       NOT NULL CHECK (octet_length(hash) = 32),
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- RLS: the vault sets app.tenant_id from the tenant_id of each internal request.
ALTER TABLE tenant_keys        ENABLE ROW LEVEL SECURITY;  ALTER TABLE tenant_keys        FORCE ROW LEVEL SECURITY;
ALTER TABLE subject_keys       ENABLE ROW LEVEL SECURITY;  ALTER TABLE subject_keys       FORCE ROW LEVEL SECURITY;
ALTER TABLE secrets            ENABLE ROW LEVEL SECURITY;  ALTER TABLE secrets            FORCE ROW LEVEL SECURITY;
ALTER TABLE reveal_audit       ENABLE ROW LEVEL SECURITY;  ALTER TABLE reveal_audit       FORCE ROW LEVEL SECURITY;
ALTER TABLE reveal_audit_heads ENABLE ROW LEVEL SECURITY;  ALTER TABLE reveal_audit_heads FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON tenant_keys
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON subject_keys
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON secrets
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON reveal_audit
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON reveal_audit_heads
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
"""

GRANTS = r"""
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'onboardkit_vault_app') THEN
    GRANT SELECT, INSERT, UPDATE ON tenant_keys, subject_keys, reveal_audit_heads TO onboardkit_vault_app;
    GRANT SELECT, INSERT         ON secrets, reveal_audit                        TO onboardkit_vault_app;
  END IF;
END
$$;
"""


def upgrade() -> None:
    for statement in split_sql(DDL) + split_sql(GRANTS):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS reveal_audit_heads CASCADE")
    op.execute("DROP TABLE IF EXISTS reveal_audit CASCADE")
    op.execute("DROP TABLE IF EXISTS secrets CASCADE")
    op.execute("DROP TABLE IF EXISTS subject_keys CASCADE")
    op.execute("DROP TABLE IF EXISTS tenant_keys CASCADE")
    op.execute("DROP FUNCTION IF EXISTS vault_forbid_mutation()")
