# ruff: noqa: E501  (CORE_DDL is a verbatim copy of the contract SQL)
"""Initial core schema: reproduces packages/contracts/db/schema.sql (CORE DATABASE section) exactly.

`CORE_DDL` below is a verbatim copy of that section; tests/test_migration_matches_contract.py fails if the
two drift. The statements around it only provision prerequisites the contract assumes (roles, the tenant
context for the seed) and the ten_default audit chain head.

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-27
"""

from __future__ import annotations

from alembic import op

from onboardkit_core.migrations.sqlsplit import split_sql

revision = "0001_initial"
down_revision: str | None = None
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None

# Runtime roles (NOLOGIN here; infra provisions LOGIN + passwords out of band, never in the repo).
PRE_DDL = r"""
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'onboardkit_app') THEN
    CREATE ROLE onboardkit_app NOLOGIN NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'onboardkit_platform') THEN
    CREATE ROLE onboardkit_platform NOLOGIN BYPASSRLS;
  END IF;
END
$$;
-- Runtime roles resolve unqualified names in public (infra grants this too; repeated here so the
-- migration is self-contained on a freshly created schema).
GRANT USAGE ON SCHEMA public TO onboardkit_app, onboardkit_platform;
-- The seed INSERT inside CORE_DDL runs under FORCE ROW LEVEL SECURITY: bind the default tenant for
-- this migration transaction only.
SELECT set_config('app.tenant_id', 'ten_default', true);
"""

CORE_DDL = r"""
-- ---------------------------------------------------------------- shared helpers
CREATE FUNCTION forbid_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'table % is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END;
$$;

-- ---------------------------------------------------------------- tenants
-- Registry of tenants. Not "tenant-scoped" in the child sense, but still RLS-protected: a tenant
-- context can see only its own row. Creation/suspension go through onboardkit_platform.
CREATE TABLE tenants (
  id            text        PRIMARY KEY
                CHECK (id ~ '^ten_(default|[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$'),
  slug          text        NOT NULL UNIQUE CHECK (slug ~ '^[a-z][a-z0-9-]{2,62}$'),
  display_name  text        NOT NULL CHECK (char_length(display_name) BETWEEN 1 AND 120),
  status        text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'offboarded')),
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  suspended_at  timestamptz,
  offboarded_at timestamptz
);

ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_self ON tenants
  USING (id = current_setting('app.tenant_id', true));

-- Seeded by the first migration (FR-10.2 default configuration).
INSERT INTO tenants (id, slug, display_name) VALUES ('ten_default', 'default', 'Default tenant');

-- ---------------------------------------------------------------- merchants
-- A merchant principal. merchants.id is also the vault subject_id for this merchant's PII.
CREATE TABLE merchants (
  id          text        PRIMARY KEY
              CHECK (id ~ '^mrc_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id   text        NOT NULL REFERENCES tenants (id),
  email_token text        CHECK (email_token ~ '^tok_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  claimed_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  CHECK ((claimed_at IS NULL) OR (email_token IS NOT NULL))
);

-- ---------------------------------------------------------------- cases
CREATE TABLE cases (
  id                         text        PRIMARY KEY
                             CHECK (id ~ '^case_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id                  text        NOT NULL REFERENCES tenants (id),
  merchant_id                text        NOT NULL,
  status                     text        NOT NULL DEFAULT 'intake'
                             CHECK (status IN ('intake', 'awaiting_confirmation', 'verifying', 'in_review',
                                               'awaiting_payment', 'live', 'declined', 'waitlisted')),
  locale                     text        NOT NULL DEFAULT 'en-US',
  -- Current draft (or confirmed) business profile: ProfileDraft fields only (business facts, no decision,
  -- tier, score or limit fields; no personal PII; tokens for anything sensitive).
  profile                    jsonb,
  profile_revision           integer     NOT NULL DEFAULT 0 CHECK (profile_revision >= 0),
  -- Written together by the workflow's confirm step (ADR-0002 pinning).
  profile_confirmed_revision integer     CHECK (profile_confirmed_revision >= 1),
  profile_confirmed_at       timestamptz,
  bundle_hash                text        CHECK (bundle_hash ~ '^[0-9a-f]{64}$'),
  bundle_version             text        CHECK (bundle_version ~ '^[0-9]+\.[0-9]+\.[0-9]+\+[0-9a-f]{12}$'),
  required_checks            text[]      NOT NULL DEFAULT '{}',
  integration                jsonb,      -- IntegrationRecommendation snapshot
  workflow_id                text        UNIQUE,
  event_seq                  bigint      NOT NULL DEFAULT 0 CHECK (event_seq >= 0),  -- last allocated case_events.seq
  live_at                    timestamptz,
  ttft_seconds               numeric(12, 3) CHECK (ttft_seconds >= 0),
  created_at                 timestamptz NOT NULL DEFAULT now(),
  updated_at                 timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, merchant_id) REFERENCES merchants (tenant_id, id),
  CHECK ((profile_confirmed_at IS NULL) = (bundle_hash IS NULL)),
  CHECK ((bundle_hash IS NULL) = (bundle_version IS NULL)),
  CHECK ((profile_confirmed_at IS NULL) = (profile_confirmed_revision IS NULL)),
  CHECK ((status <> 'live') OR (live_at IS NOT NULL AND ttft_seconds IS NOT NULL))
);
CREATE INDEX cases_tenant_status_idx ON cases (tenant_id, status, created_at);

-- ---------------------------------------------------------------- case_messages
-- Chat transcript. body is merchant/agent free text: never logged, never copied into case_events,
-- workflow inputs or telemetry. Retention is set by ADR-0014 (Proposed, M4).
CREATE TABLE case_messages (
  id          text        PRIMARY KEY
              CHECK (id ~ '^msg_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id   text        NOT NULL REFERENCES tenants (id),
  case_id     text        NOT NULL,
  role        text        NOT NULL CHECK (role IN ('merchant', 'agent')),
  body        text        NOT NULL CHECK (char_length(body) BETWEEN 1 AND 4000),
  template_id text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id)
);
CREATE INDEX case_messages_case_idx ON case_messages (case_id, created_at);

-- ---------------------------------------------------------------- case_events
-- Ordered, append-only case event log. Source for SSE replay (seq > cursor) and for CloudEvents.
-- payload holds the CloudEvent `data` (or the SSE-only event data): ids, codes, numbers. Never PII,
-- free text or vendor payloads; agent.message stores message_id only.
-- seq allocation: UPDATE cases SET event_seq = event_seq + 1 ... RETURNING event_seq, in the same
-- transaction as the INSERT; publish to Redis `case:{case_id}` after commit.
CREATE TABLE case_events (
  tenant_id   text        NOT NULL REFERENCES tenants (id),
  case_id     text        NOT NULL,
  seq         bigint      NOT NULL CHECK (seq >= 1),
  id          text        NOT NULL UNIQUE
              CHECK (id ~ '^evt_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  type        text        NOT NULL CHECK (type ~ '^[a-z]+(\.[a-z_]+)+$'),   -- e.g. profile.drafted
  payload     jsonb       NOT NULL DEFAULT '{}'::jsonb,
  occurred_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (case_id, seq),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id)
);
CREATE TRIGGER case_events_append_only BEFORE UPDATE OR DELETE ON case_events
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- case_checks
-- Latest state of each required check (one row per case x check). Full results used for the decision
-- are snapshotted into decisions.inputs.
CREATE TABLE case_checks (
  tenant_id    text        NOT NULL REFERENCES tenants (id),
  case_id      text        NOT NULL,
  check_name   text        NOT NULL CHECK (check_name ~ '^[a-z][a-z0-9_]{1,63}$'),
  status       text        NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending', 'action_required', 'pass', 'warn', 'review', 'fail',
                                 'needs_document', 'error')),
  provider     text        CHECK (provider IN ('persona', 'opensanctions', 'middesk', 'paypal', 'fetcher', 'mock')),
  vendor_mode  text        CHECK (vendor_mode IN ('mock', 'sandbox', 'live')),
  vendor_ref   text        CHECK (vendor_ref ~ '^[A-Za-z0-9_.:-]{1,128}$'),  -- e.g. Persona inquiry id
  action_url   text,
  match_score  numeric(5, 4) CHECK (match_score BETWEEN 0 AND 1),
  error_code   text,
  attempt      integer     NOT NULL DEFAULT 1 CHECK (attempt >= 1),
  started_at   timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (case_id, check_name),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id)
);
CREATE UNIQUE INDEX case_checks_vendor_ref_idx ON case_checks (provider, vendor_ref) WHERE vendor_ref IS NOT NULL;

-- ---------------------------------------------------------------- decisions
-- Append-only. Produced only by the policy engine (or an analyst, M2), always against the case's pinned
-- bundle. inputs = canonical JSON of everything decide() consumed (confirmed profile facts, check
-- results, signals) so replay reproduces the decision exactly (FR-3.5).
CREATE TABLE decisions (
  id                  text        PRIMARY KEY
                      CHECK (id ~ '^dec_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id           text        NOT NULL REFERENCES tenants (id),
  case_id             text        NOT NULL,
  tier                text        NOT NULL CHECK (tier IN ('T1_AUTO_APPROVE', 'T2_CONDITIONAL', 'T3_REVIEW', 'DECLINE')),
  risk_score          integer     NOT NULL CHECK (risk_score >= 0),
  reason_codes        text[]      NOT NULL DEFAULT '{}',
  condition_codes     text[]      NOT NULL DEFAULT '{}',
  monthly_limit_minor bigint      CHECK (monthly_limit_minor >= 0),
  currency            char(3)     CHECK (currency ~ '^[A-Z]{3}$'),
  legal_prohibition   boolean     NOT NULL DEFAULT false,
  template_id         text        NOT NULL,
  bundle_hash         text        NOT NULL CHECK (bundle_hash ~ '^[0-9a-f]{64}$'),
  bundle_version      text        NOT NULL,
  decided_by_kind     text        NOT NULL CHECK (decided_by_kind IN ('policy_engine', 'analyst')),
  decided_by          text        NOT NULL,   -- 'policy_engine' or the analyst's IdP subject id
  inputs              jsonb       NOT NULL,
  inputs_sha256       text        NOT NULL CHECK (inputs_sha256 ~ '^[0-9a-f]{64}$'),
  supersedes_id       text        REFERENCES decisions (id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id),
  CHECK ((monthly_limit_minor IS NULL) = (currency IS NULL)),
  -- ADR-0001 D6: automation declines only on a legal prohibition.
  CHECK (tier <> 'DECLINE' OR legal_prohibition OR decided_by_kind = 'analyst'),
  CHECK (decided_by_kind <> 'policy_engine' OR decided_by = 'policy_engine')
);
CREATE INDEX decisions_case_idx ON decisions (case_id, created_at);
CREATE TRIGGER decisions_append_only BEFORE UPDATE OR DELETE ON decisions
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- payment_artifacts
CREATE TABLE payment_artifacts (
  id           text        PRIMARY KEY
               CHECK (id ~ '^pay_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id    text        NOT NULL REFERENCES tenants (id),
  case_id      text        NOT NULL,
  provider     text        NOT NULL CHECK (provider IN ('paypal', 'mock')),
  order_id     text        NOT NULL CHECK (order_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  amount_minor bigint      NOT NULL CHECK (amount_minor >= 0),
  currency     char(3)     NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
  approve_url  text        NOT NULL,
  sandbox      boolean     NOT NULL,
  status       text        NOT NULL DEFAULT 'link_created' CHECK (status IN ('link_created', 'completed', 'expired')),
  created_at   timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  UNIQUE (provider, order_id),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id),
  CHECK ((status = 'completed') = (completed_at IS NOT NULL))
);

-- ---------------------------------------------------------------- webhook_receipts
-- One row per verified vendor webhook; the primary key is the de-duplication key. Only the body hash is
-- stored, never the body. Rows are written after the tenant is resolved (see resolve_vendor_ref).
CREATE TABLE webhook_receipts (
  provider        text        NOT NULL CHECK (provider IN ('paypal', 'persona', 'middesk', 'mock')),
  vendor_event_id text        NOT NULL CHECK (char_length(vendor_event_id) BETWEEN 1 AND 128),
  tenant_id       text        NOT NULL REFERENCES tenants (id),
  case_id         text        NOT NULL,
  event_type      text        NOT NULL CHECK (char_length(event_type) BETWEEN 1 AND 128),
  body_sha256     text        NOT NULL CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
  received_at     timestamptz NOT NULL DEFAULT now(),
  signalled_at    timestamptz,                                -- when DBOS send() succeeded
  PRIMARY KEY (provider, vendor_event_id),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id)
);

-- Cross-tenant lookup used by the webhook handler BEFORE a tenant context exists: maps a vendor
-- reference (PayPal order id, Persona inquiry id) to its (tenant_id, case_id). SECURITY DEFINER with a
-- pinned search_path; returns ids only. Executable by onboardkit_app; owned by onboardkit_platform.
CREATE FUNCTION resolve_vendor_ref(p_provider text, p_ref text)
RETURNS TABLE (tenant_id text, case_id text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT pa.tenant_id, pa.case_id FROM public.payment_artifacts pa
   WHERE pa.provider = p_provider AND pa.order_id = p_ref
  UNION ALL
  SELECT cc.tenant_id, cc.case_id FROM public.case_checks cc
   WHERE cc.provider = p_provider AND cc.vendor_ref = p_ref
  LIMIT 1;
$$;

-- ---------------------------------------------------------------- idempotency_keys
-- Idempotency-Key store (24 h). Scope = (tenant, principal, method, route, key). Same key + same
-- request_sha256 -> replay the stored response; different hash -> 422; status in_progress -> 409.
-- Bearer tokens are never stored: POST /v1/sessions stores its body without session_token and the API
-- mints a fresh token on replay. Anonymous principal = 'anonymous'.
CREATE TABLE idempotency_keys (
  tenant_id        text        NOT NULL REFERENCES tenants (id),
  principal        text        NOT NULL CHECK (char_length(principal) BETWEEN 1 AND 200),
  method           text        NOT NULL CHECK (method IN ('POST', 'PUT', 'PATCH', 'DELETE')),
  route            text        NOT NULL CHECK (char_length(route) BETWEEN 1 AND 300),  -- concrete path, e.g. /v1/cases/case_.../confirm
  key              text        NOT NULL CHECK (char_length(key) BETWEEN 16 AND 255),
  request_sha256   text        NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
  status           text        NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'completed')),
  response_status  integer     CHECK (response_status BETWEEN 100 AND 599),
  response_headers jsonb,
  response_body    jsonb,
  created_at       timestamptz NOT NULL DEFAULT now(),
  expires_at       timestamptz NOT NULL DEFAULT (now() + interval '24 hours'),
  PRIMARY KEY (tenant_id, principal, method, route, key),
  CHECK ((status = 'completed') = (response_status IS NOT NULL))
);
CREATE INDEX idempotency_keys_expiry_idx ON idempotency_keys (expires_at);

-- ---------------------------------------------------------------- audit_log (per-tenant hash chain)
-- hash = sha256( prev_hash || JCS(entry) ), where entry is the JSON object of every column below except
-- prev_hash and hash, canonicalized with RFC 8785 (JCS). The first entry of a chain has
-- prev_hash = 32 zero bytes. seq is gap-free per tenant. Appends lock the chain head row
-- (SELECT ... FROM audit_chain_heads WHERE tenant_id = $1 FOR UPDATE) and update it in the same
-- transaction. details holds ids/codes only: never PII, free text or vendor payloads.
CREATE TABLE audit_log (
  tenant_id   text        NOT NULL REFERENCES tenants (id),
  seq         bigint      NOT NULL CHECK (seq >= 1),
  occurred_at timestamptz NOT NULL,
  actor_type  text        NOT NULL CHECK (actor_type IN ('system', 'merchant', 'staff', 'service')),
  actor_id    text        NOT NULL,   -- pseudonymous: mrc_ id, IdP subject id, or service name
  action      text        NOT NULL CHECK (action ~ '^[a-z]+(\.[a-z_]+)+$'),   -- e.g. decision.created
  object_type text        NOT NULL,
  object_id   text        NOT NULL,
  case_id     text,
  bundle_hash text        CHECK (bundle_hash ~ '^[0-9a-f]{64}$'),
  details     jsonb       NOT NULL DEFAULT '{}'::jsonb,
  prev_hash   bytea       NOT NULL CHECK (octet_length(prev_hash) = 32),
  hash        bytea       NOT NULL UNIQUE CHECK (octet_length(hash) = 32),
  PRIMARY KEY (tenant_id, seq)
);
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE audit_chain_heads (
  tenant_id  text        PRIMARY KEY REFERENCES tenants (id),
  seq        bigint      NOT NULL CHECK (seq >= 0),
  hash       bytea       NOT NULL CHECK (octet_length(hash) = 32),
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Platform chain for platform-admin actions (ADR-0012, ADR-0016). Not tenant-scoped: only
-- onboardkit_platform can read or append. Same hashing rules as audit_log.
CREATE TABLE platform_audit_log (
  seq              bigint      PRIMARY KEY CHECK (seq >= 1),
  occurred_at      timestamptz NOT NULL,
  actor_type       text        NOT NULL CHECK (actor_type IN ('system', 'staff', 'service')),
  actor_id         text        NOT NULL,
  action           text        NOT NULL CHECK (action ~ '^[a-z]+(\.[a-z_]+)+$'),   -- e.g. tenant.created
  object_type      text        NOT NULL,
  object_id        text        NOT NULL,
  target_tenant_id text        REFERENCES tenants (id),
  details          jsonb       NOT NULL DEFAULT '{}'::jsonb,
  prev_hash        bytea       NOT NULL CHECK (octet_length(prev_hash) = 32),
  hash             bytea       NOT NULL UNIQUE CHECK (octet_length(hash) = 32)
);
CREATE TRIGGER platform_audit_log_append_only BEFORE UPDATE OR DELETE ON platform_audit_log
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE platform_audit_chain_head (
  singleton  boolean     PRIMARY KEY DEFAULT true CHECK (singleton),
  seq        bigint      NOT NULL CHECK (seq >= 0),
  hash       bytea       NOT NULL CHECK (octet_length(hash) = 32),
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- row-level security (tenant-scoped)
ALTER TABLE merchants          ENABLE ROW LEVEL SECURITY;  ALTER TABLE merchants          FORCE ROW LEVEL SECURITY;
ALTER TABLE cases              ENABLE ROW LEVEL SECURITY;  ALTER TABLE cases              FORCE ROW LEVEL SECURITY;
ALTER TABLE case_messages      ENABLE ROW LEVEL SECURITY;  ALTER TABLE case_messages      FORCE ROW LEVEL SECURITY;
ALTER TABLE case_events        ENABLE ROW LEVEL SECURITY;  ALTER TABLE case_events        FORCE ROW LEVEL SECURITY;
ALTER TABLE case_checks        ENABLE ROW LEVEL SECURITY;  ALTER TABLE case_checks        FORCE ROW LEVEL SECURITY;
ALTER TABLE decisions          ENABLE ROW LEVEL SECURITY;  ALTER TABLE decisions          FORCE ROW LEVEL SECURITY;
ALTER TABLE payment_artifacts  ENABLE ROW LEVEL SECURITY;  ALTER TABLE payment_artifacts  FORCE ROW LEVEL SECURITY;
ALTER TABLE webhook_receipts   ENABLE ROW LEVEL SECURITY;  ALTER TABLE webhook_receipts   FORCE ROW LEVEL SECURITY;
ALTER TABLE idempotency_keys   ENABLE ROW LEVEL SECURITY;  ALTER TABLE idempotency_keys   FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_log          ENABLE ROW LEVEL SECURITY;  ALTER TABLE audit_log          FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_chain_heads  ENABLE ROW LEVEL SECURITY;  ALTER TABLE audit_chain_heads  FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON merchants
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON cases
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON case_messages
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON case_events
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON case_checks
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON decisions
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON payment_artifacts
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON webhook_receipts
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON idempotency_keys
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON audit_log
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON audit_chain_heads
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

-- ---------------------------------------------------------------- grants (runtime role)
GRANT SELECT                         ON payment_artifacts, case_checks            TO onboardkit_platform;  -- for resolve_vendor_ref
GRANT SELECT                         ON tenants                                   TO onboardkit_app;
GRANT SELECT, INSERT, UPDATE         ON merchants, cases, case_checks,
                                        payment_artifacts, webhook_receipts,
                                        audit_chain_heads                         TO onboardkit_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency_keys                          TO onboardkit_app;  -- DELETE: expiry purge
GRANT SELECT, INSERT                 ON case_messages, case_events, decisions,
                                        audit_log                                 TO onboardkit_app;
REVOKE ALL                           ON FUNCTION resolve_vendor_ref(text, text)   FROM PUBLIC;  -- Postgres grants EXECUTE to PUBLIC by default
GRANT EXECUTE                        ON FUNCTION resolve_vendor_ref(text, text)   TO onboardkit_app;
REVOKE ALL ON platform_audit_log, platform_audit_chain_head FROM onboardkit_app;
GRANT SELECT, INSERT, UPDATE         ON tenants, platform_audit_chain_head        TO onboardkit_platform;
GRANT SELECT, INSERT                 ON platform_audit_log                        TO onboardkit_platform;
"""

# resolve_vendor_ref must be owned by the BYPASSRLS platform role (SECURITY DEFINER, schema.sql).
# Changing a function's owner needs SET ROLE on the new owner plus CREATE on the schema for it, so the
# migration role must be a member of onboardkit_platform (infra init: GRANT onboardkit_platform TO
# onboardkit_owner). CREATE is granted only for the ownership transfer and revoked straight after.
POST_DDL = r"""
INSERT INTO audit_chain_heads (tenant_id, seq, hash) VALUES ('ten_default', 0, decode(repeat('00', 32), 'hex'));
DO $$
BEGIN
  IF NOT pg_has_role(current_user, 'onboardkit_platform', 'MEMBER') THEN
    RAISE EXCEPTION 'migration role % must be a member of onboardkit_platform to own resolve_vendor_ref (GRANT onboardkit_platform TO %)', current_user, current_user;
  END IF;
  GRANT CREATE ON SCHEMA public TO onboardkit_platform;
  ALTER FUNCTION resolve_vendor_ref(text, text) OWNER TO onboardkit_platform;
  REVOKE CREATE ON SCHEMA public FROM onboardkit_platform;
END
$$;
"""

DOWN_DDL = r"""
DROP FUNCTION IF EXISTS resolve_vendor_ref(text, text);
DROP TABLE IF EXISTS platform_audit_chain_head, platform_audit_log, audit_chain_heads, audit_log,
  idempotency_keys, webhook_receipts, payment_artifacts, decisions, case_checks, case_events,
  case_messages, cases, merchants, tenants CASCADE;
DROP FUNCTION IF EXISTS forbid_mutation();
"""


def _run(sql: str) -> None:
    for statement in split_sql(sql):
        op.get_bind().exec_driver_sql(statement)


def upgrade() -> None:
    _run(PRE_DDL)
    _run(CORE_DDL)
    _run(POST_DDL)


def downgrade() -> None:
    # Development only: production migrations are forward-only (standards §6).
    _run(DOWN_DDL)
