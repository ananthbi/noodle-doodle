-- =====================================================================================================
-- OnboardKit reference DDL (contract C-5). PostgreSQL 16+.
--
-- This file is the CONTRACT that Alembic migrations must match (core: packages/core, vault:
-- services/vault). It is not executed directly. Narrative, invariants and the PII classification of
-- every column are in docs/architecture/data-model.md.
--
-- Invariants (docs/plan/backlog-m0-m1.md, ADR-0016):
--   * Every tenant-scoped table has tenant_id NOT NULL + ENABLE/FORCE ROW LEVEL SECURITY + a policy on
--     current_setting('app.tenant_id', true). missing_ok = true makes an unset context match NO rows
--     (fail closed) instead of raising.
--   * Child rows reference parents with composite (tenant_id, id) foreign keys, so a row can never point
--     at another tenant's parent.
--   * The app sets the context per transaction:  SELECT set_config('app.tenant_id', $1, true);
--   * Append-only tables (case_events, decisions, audit_log, platform_audit_log, reveal_audit) reject
--     UPDATE/DELETE via trigger and grants.
--   * No raw PII in the core DB: personal data lives in the vault and core stores tok_ tokens only.
--   * IDs: prefixed canonical lowercase UUIDv7 text; ten_default is the seeded default tenant.
--
-- Roles (provisioned by infra/migrations; shown for reference, no passwords here):
--   onboardkit_owner     owns objects, runs migrations. Not used at runtime.
--   onboardkit_app       runtime role for api/worker. NOBYPASSRLS.
--   onboardkit_platform  platform-admin operations (tenant CRUD, cross-tenant webhook resolution
--                        functions). BYPASSRLS. Every platform-admin write and admin read (tenant
--                        create, tenant list) is written to platform_audit_log. The webhook lookup
--                        resolve_vendor_ref runs as this role (SECURITY DEFINER) without an audit row:
--                        it is a narrow read returning ids only, and the receipt it leads to is recorded.
--   onboardkit_vault_app runtime role for the vault service (vault DB only). NOBYPASSRLS.
-- =====================================================================================================


-- #####################################################################################################
-- CORE DATABASE  (DATABASE_URL, db name "onboardkit")
-- #####################################################################################################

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
-- Not written to platform_audit_log (a narrow ids-only read on the hot webhook path); the resulting
-- webhook_receipts row records each verified use.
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


-- #####################################################################################################
-- VAULT DATABASE  (VAULT_DATABASE_URL, db name "onboardkit_vault"; a separate Neon project in
-- sandbox/prod, ADR-0006). Only services/vault connects. No foreign keys to the core DB.
--
-- Envelope encryption (ADR-0006, ADR-0016):
--   KEK (DEV_KEK_B64 locally; KMS adapter later) wraps a per-tenant key (tenant_keys.wrapped_key);
--   the tenant key wraps a per-subject data key (subject_keys.wrapped_key); the subject data key
--   encrypts each secret with AES-256-GCM, 96-bit random nonce, and
--   AAD = UTF-8 "<token>|<tenant_id>|<subject_id>|<field>" so ciphertexts cannot be swapped between rows.
--   Crypto-shredding a subject = NULL its wrapped_key; a tenant = NULL the tenant key (subject to legal
--   hold, M4). Ciphertexts become undecryptable; reveal returns 410.
-- #####################################################################################################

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

GRANT SELECT, INSERT, UPDATE ON tenant_keys, subject_keys, reveal_audit_heads TO onboardkit_vault_app;
GRANT SELECT, INSERT         ON secrets, reveal_audit                        TO onboardkit_vault_app;
-- secrets rows are never updated; shredding acts on the wrapped keys only.
