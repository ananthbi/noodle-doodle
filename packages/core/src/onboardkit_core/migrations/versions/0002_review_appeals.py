# ruff: noqa: E501  (M2_DDL is a verbatim copy of the contract SQL)
"""M2 review and appeals: reproduces the "M2 review and appeals" section of packages/contracts/db/schema.sql.

`M2_DDL` is a verbatim copy of that section (from its marker to the VAULT section);
tests/test_migration_contract.py fails if the two drift.

Revision ID: 0002_review_appeals
Revises: 0001_initial
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

from onboardkit_core.migrations.sqlsplit import split_sql

revision = "0002_review_appeals"
down_revision: str | None = "0001_initial"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None

M2_DDL = r"""
-- ---------------------------------------------------------------- M2 review and appeals (0002_review_appeals)
ALTER TABLE decisions ADD CONSTRAINT decisions_tenant_id_id_key UNIQUE (tenant_id, id);

-- ---------------------------------------------------------------- policy_bundles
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
"""

DOWN_DDL = r"""
DROP TABLE IF EXISTS analyst_decisions, review_summaries, review_assignments, review_queue,
  appeal_statements, appeals, case_signals, policy_bundles CASCADE;
ALTER TABLE decisions DROP CONSTRAINT IF EXISTS decisions_tenant_id_id_key;
"""


def _run(sql: str) -> None:
    for statement in split_sql(sql):
        op.get_bind().exec_driver_sql(statement)


def upgrade() -> None:
    _run(M2_DDL)


def downgrade() -> None:
    # Development only: production migrations are forward-only (standards §6).
    _run(DOWN_DDL)
