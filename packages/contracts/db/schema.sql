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

-- ---------------------------------------------------------------- M2 review and appeals (0002_review_appeals)
-- Everything from this marker to the VAULT section ships in core migration 0002_review_appeals (ADR-0001 human
-- decisions and appeals, ADR-0002 pinned bundles, ADR-0010 analyst roles). Staff are identified only by their
-- IdP subject id (token `sub`): opaque, and by CHECK never containing '@', so no email address lands here.
-- Analyst decisions are ordinary `decisions` rows (decided_by_kind = 'analyst'); analyst_decisions links them
-- to the work item, reason code and note.

-- Composite (tenant_id, id) target so M2 children reference decisions without crossing tenants.
ALTER TABLE decisions ADD CONSTRAINT decisions_tenant_id_id_key UNIQUE (tenant_id, id);

-- ---------------------------------------------------------------- policy_bundles
-- Append-only, content-addressed copy of every bundle a case pins, so analyst decisions and replay use the
-- pinned bundle after packs change (ADR-0002). The worker's pin step inserts it (ON CONFLICT DO NOTHING) in the
-- transaction that sets cases.bundle_hash. canonical_json is Bundle.canonical_json(); its sha256 is bundle_hash
-- (verified by the loader on read).
CREATE TABLE policy_bundles (
  tenant_id      text        NOT NULL REFERENCES tenants (id),
  bundle_hash    text        NOT NULL CHECK (bundle_hash ~ '^[0-9a-f]{64}$'),
  bundle_version text        NOT NULL CHECK (bundle_version ~ '^[0-9]+\.[0-9]+\.[0-9]+\+[0-9a-f]{12}$'),
  canonical_json text        NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, bundle_hash)
);
CREATE TRIGGER policy_bundles_append_only BEFORE UPDATE OR DELETE ON policy_bundles
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- case_signals
-- Append-only signals with their source, for the evidence pack (J3). excerpt is attacker-controllable website
-- text, capped at capture: never logged, never in events, workflow inputs or telemetry, rendered to analysts as
-- inert fenced text and sent to an LLM only fenced. Chat-message sources reference the msg_ id instead of
-- copying text.
CREATE TABLE case_signals (
  id                text        PRIMARY KEY
                    CHECK (id ~ '^sig_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id         text        NOT NULL REFERENCES tenants (id),
  case_id           text        NOT NULL,
  code              text        NOT NULL CHECK (code ~ '^[a-z][a-z0-9_]{1,63}$'),
  source_kind       text        NOT NULL CHECK (source_kind IN ('website', 'merchant_message', 'check', 'policy', 'system')),
  source_ref        text        CHECK (source_ref ~ '^[A-Za-z0-9_.:-]{1,128}$'),
  source_url        text        CHECK (char_length(source_url) BETWEEN 1 AND 2048),
  excerpt           text        CHECK (char_length(excerpt) BETWEEN 1 AND 1000),
  excerpt_truncated boolean     NOT NULL DEFAULT false,
  content_sha256    text        CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  detector          text        NOT NULL CHECK (detector ~ '^[a-z][a-z0-9_.:-]{1,63}$'),
  detected_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id),
  CHECK ((excerpt IS NULL) OR (source_kind = 'website')),
  CHECK ((source_url IS NULL) OR (source_kind = 'website'))
);
CREATE INDEX case_signals_case_idx ON case_signals (case_id, detected_at);
CREATE TRIGGER case_signals_append_only BEFORE UPDATE OR DELETE ON case_signals
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- appeals
-- Append-only. Opened by the worker on every decline, automated (legal prohibition, ADR-0001 D6) or analyst:
-- each case is appealable once (Balaji 2026-11-30), decided by a senior_analyst who did not make the appealed
-- decision. Open/decided is derived from analyst_decisions (mirrored on review_queue).
CREATE TABLE appeals (
  id                   text        PRIMARY KEY
                       CHECK (id ~ '^apl_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id            text        NOT NULL REFERENCES tenants (id),
  case_id              text        NOT NULL,
  appealed_decision_id text        NOT NULL,
  sla_business_days    integer     NOT NULL CHECK (sla_business_days BETWEEN 1 AND 60),
  opened_at            timestamptz NOT NULL DEFAULT now(),
  due_at               timestamptz NOT NULL,
  UNIQUE (tenant_id, id),
  UNIQUE (appealed_decision_id),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id),
  FOREIGN KEY (tenant_id, appealed_decision_id) REFERENCES decisions (tenant_id, id),
  CHECK (due_at > opened_at)
);
CREATE INDEX appeals_case_idx ON appeals (case_id, opened_at);
CREATE TRIGGER appeals_append_only BEFORE UPDATE OR DELETE ON appeals
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- appeal_statements
-- Append-only merchant statements. body is merchant free text with the same handling as case_messages.body.
-- The api caps statements per appeal (pack review.max_appeal_statements).
CREATE TABLE appeal_statements (
  id         text        PRIMARY KEY
             CHECK (id ~ '^aps_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id  text        NOT NULL REFERENCES tenants (id),
  appeal_id  text        NOT NULL,
  body       text        NOT NULL CHECK (char_length(body) BETWEEN 1 AND 4000),
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, appeal_id) REFERENCES appeals (tenant_id, id)
);
CREATE INDEX appeal_statements_appeal_idx ON appeal_statements (appeal_id, created_at);
CREATE TRIGGER appeal_statements_append_only BEFORE UPDATE OR DELETE ON appeal_statements
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- review_queue
-- One row per human work item: a T3 case (kind 'review') or an appeal (kind 'appeal'). Updatable projection:
-- assignment and closure change in place; history is in review_assignments, analyst_decisions and audit_log.
-- Filter columns are copied from the confirmed profile when the item opens, so the queue never reads
-- cases.profile. At most one open item per case.
CREATE TABLE review_queue (
  id                    text        PRIMARY KEY
                        CHECK (id ~ '^rvw_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id             text        NOT NULL REFERENCES tenants (id),
  case_id               text        NOT NULL,
  kind                  text        NOT NULL CHECK (kind IN ('review', 'appeal')),
  opened_decision_id    text        NOT NULL,
  appeal_id             text,
  industry_id           text        NOT NULL CHECK (industry_id ~ '^[a-z_][a-z0-9_]{1,63}$'),
  region_id             text        NOT NULL CHECK (region_id ~ '^[a-z]{2}$'),
  country               char(2)     NOT NULL CHECK (country ~ '^[A-Z]{2}$'),
  segment               text        NOT NULL CHECK (segment IN ('sole_prop', 'smb', 'enterprise')),
  reason_codes          text[]      NOT NULL DEFAULT '{}',
  has_injection_signal  boolean     NOT NULL DEFAULT false,
  opened_at             timestamptz NOT NULL DEFAULT now(),
  due_at                timestamptz NOT NULL,
  assignee_sub          text        CHECK (assignee_sub ~ '^[A-Za-z0-9|._:-]{1,255}$'),
  assigned_at           timestamptz,
  closed_at             timestamptz,
  closed_by_decision_id text,
  updated_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, case_id) REFERENCES cases (tenant_id, id),
  FOREIGN KEY (tenant_id, opened_decision_id) REFERENCES decisions (tenant_id, id),
  FOREIGN KEY (tenant_id, closed_by_decision_id) REFERENCES decisions (tenant_id, id),
  FOREIGN KEY (tenant_id, appeal_id) REFERENCES appeals (tenant_id, id),
  CHECK ((kind = 'appeal') = (appeal_id IS NOT NULL)),
  CHECK ((assignee_sub IS NULL) = (assigned_at IS NULL)),
  CHECK ((closed_at IS NULL) = (closed_by_decision_id IS NULL)),
  CHECK (due_at > opened_at)
);
CREATE UNIQUE INDEX review_queue_one_open_per_case_idx ON review_queue (case_id) WHERE closed_at IS NULL;
CREATE INDEX review_queue_open_due_idx ON review_queue (tenant_id, due_at, id) WHERE closed_at IS NULL;
CREATE INDEX review_queue_open_assignee_idx ON review_queue (tenant_id, assignee_sub, due_at, id) WHERE closed_at IS NULL;
CREATE INDEX review_queue_open_filter_idx ON review_queue (tenant_id, industry_id, country, due_at) WHERE closed_at IS NULL;

-- ---------------------------------------------------------------- review_assignments
-- Append-only assignment history (assignee_sub = the analyst assigned or unassigned).
CREATE TABLE review_assignments (
  id             text        PRIMARY KEY
                 CHECK (id ~ '^asg_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id      text        NOT NULL REFERENCES tenants (id),
  review_item_id text        NOT NULL,
  action         text        NOT NULL CHECK (action IN ('assigned', 'unassigned')),
  assignee_sub   text        NOT NULL CHECK (assignee_sub ~ '^[A-Za-z0-9|._:-]{1,255}$'),
  actor_sub      text        NOT NULL CHECK (actor_sub ~ '^[A-Za-z0-9|._:-]{1,255}$'),
  created_at     timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, review_item_id) REFERENCES review_queue (tenant_id, id)
);
CREATE INDEX review_assignments_item_idx ON review_assignments (review_item_id, created_at);
CREATE TRIGGER review_assignments_append_only BEFORE UPDATE OR DELETE ON review_assignments
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- review_summaries
-- Append-only advisory reviewer summaries (FR-4.2 P1, ADR-0015). Written by the worker, never on a request
-- path. claims = [{text, citations[]}] where every citation is an evidence ref; unresolvable claims are dropped
-- before display. No tier, score, limit or decision field (schema-tested); never a decision input.
CREATE TABLE review_summaries (
  id              text        PRIMARY KEY
                  CHECK (id ~ '^rsm_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id       text        NOT NULL REFERENCES tenants (id),
  review_item_id  text        NOT NULL,
  generator       text        NOT NULL CHECK (generator IN ('offline', 'anthropic')),
  model           text        CHECK (char_length(model) BETWEEN 1 AND 100),
  prompt_version  text        NOT NULL CHECK (prompt_version ~ '^[A-Za-z0-9._-]{1,64}$'),
  claims          jsonb       NOT NULL CHECK (jsonb_typeof(claims) = 'array'),
  evidence_sha256 text        NOT NULL CHECK (evidence_sha256 ~ '^[0-9a-f]{64}$'),
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, review_item_id) REFERENCES review_queue (tenant_id, id)
);
CREATE INDEX review_summaries_item_idx ON review_summaries (review_item_id, created_at);
CREATE TRIGGER review_summaries_append_only BEFORE UPDATE OR DELETE ON review_summaries
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- analyst_decisions
-- Append-only link from a work item to the decisions row it produced. Four-eyes (P1): a decline is first a
-- 'proposed' row without decision_id; a second analyst's 'confirmed' (with decision_id) or 'rejected' row
-- references it via proposal_id. The api enforces confirmer <> proposer. note is analyst free text: never
-- logged, never in events.
CREATE TABLE analyst_decisions (
  id                text        PRIMARY KEY
                    CHECK (id ~ '^adc_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
  tenant_id         text        NOT NULL REFERENCES tenants (id),
  review_item_id    text        NOT NULL,
  stage             text        NOT NULL DEFAULT 'final' CHECK (stage IN ('final', 'proposed', 'confirmed', 'rejected')),
  outcome           text        NOT NULL CHECK (outcome IN ('approve', 'decline', 'uphold', 'overturn')),
  reason_code       text        NOT NULL CHECK (reason_code ~ '^[a-z][a-z0-9_]{1,63}$'),
  note              text        CHECK (char_length(note) BETWEEN 1 AND 2000),
  decision_id       text,
  proposal_id       text,
  analyst_sub       text        NOT NULL CHECK (analyst_sub ~ '^[A-Za-z0-9|._:-]{1,255}$'),
  analyst_role      text        NOT NULL CHECK (analyst_role IN ('analyst', 'senior_analyst')),
  summary_id        text,
  summary_agreement text        CHECK (summary_agreement IN ('agree', 'disagree', 'not_used')),
  created_at        timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (decision_id),
  UNIQUE (proposal_id),
  FOREIGN KEY (tenant_id, review_item_id) REFERENCES review_queue (tenant_id, id),
  FOREIGN KEY (tenant_id, decision_id) REFERENCES decisions (tenant_id, id),
  FOREIGN KEY (tenant_id, proposal_id) REFERENCES analyst_decisions (tenant_id, id),
  FOREIGN KEY (tenant_id, summary_id) REFERENCES review_summaries (tenant_id, id),
  CHECK ((stage IN ('final', 'confirmed')) = (decision_id IS NOT NULL)),
  CHECK ((stage IN ('confirmed', 'rejected')) = (proposal_id IS NOT NULL)),
  CHECK (stage <> 'proposed' OR outcome = 'decline'),
  CHECK (outcome IN ('approve', 'overturn') OR stage IN ('confirmed', 'rejected') OR note IS NOT NULL)
);
CREATE INDEX analyst_decisions_item_idx ON analyst_decisions (review_item_id, created_at);
CREATE TRIGGER analyst_decisions_append_only BEFORE UPDATE OR DELETE ON analyst_decisions
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---------------------------------------------------------------- M2 row-level security and grants
ALTER TABLE policy_bundles     ENABLE ROW LEVEL SECURITY;  ALTER TABLE policy_bundles     FORCE ROW LEVEL SECURITY;
ALTER TABLE case_signals       ENABLE ROW LEVEL SECURITY;  ALTER TABLE case_signals       FORCE ROW LEVEL SECURITY;
ALTER TABLE appeals            ENABLE ROW LEVEL SECURITY;  ALTER TABLE appeals            FORCE ROW LEVEL SECURITY;
ALTER TABLE appeal_statements  ENABLE ROW LEVEL SECURITY;  ALTER TABLE appeal_statements  FORCE ROW LEVEL SECURITY;
ALTER TABLE review_queue       ENABLE ROW LEVEL SECURITY;  ALTER TABLE review_queue       FORCE ROW LEVEL SECURITY;
ALTER TABLE review_assignments ENABLE ROW LEVEL SECURITY;  ALTER TABLE review_assignments FORCE ROW LEVEL SECURITY;
ALTER TABLE review_summaries   ENABLE ROW LEVEL SECURITY;  ALTER TABLE review_summaries   FORCE ROW LEVEL SECURITY;
ALTER TABLE analyst_decisions  ENABLE ROW LEVEL SECURITY;  ALTER TABLE analyst_decisions  FORCE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON policy_bundles
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON case_signals
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON appeals
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON appeal_statements
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON review_queue
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON review_assignments
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON review_summaries
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY tenant_isolation ON analyst_decisions
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT         ON policy_bundles, case_signals, appeals, appeal_statements,
                                review_assignments, review_summaries, analyst_decisions TO onboardkit_app;
GRANT SELECT, INSERT, UPDATE ON review_queue                                       TO onboardkit_app;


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
