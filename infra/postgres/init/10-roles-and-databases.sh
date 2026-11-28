#!/usr/bin/env bash
# Creates the OnboardKit roles and databases (local compose + CI integration tests only).
# Role model: packages/contracts/db/schema.sql header and docs/architecture/data-model.md.
#
#   onboardkit_owner        owns the core DB objects, runs core migrations. Not used at runtime.
#   onboardkit_app          api/worker runtime role. NOBYPASSRLS. Also owns the DBOS system DB.
#   onboardkit_platform     platform-admin operations. BYPASSRLS (every use is audited by the app).
#   onboardkit_vault_owner  owns the vault DB objects, runs vault migrations.
#   onboardkit_vault_app    vault runtime role. NOBYPASSRLS. The only runtime role that can reach the vault DB.
#
# Runs two ways:
#   1. postgres image entrypoint (/docker-entrypoint-initdb.d), via the local socket as $POSTGRES_USER.
#   2. CI: PGHOST/PGPORT/PGPASSWORD exported, `bash infra/postgres/init/10-roles-and-databases.sh`.
# Idempotent. Passwords are local-dev placeholders unless overridden by env; never use them anywhere else.
set -euo pipefail

: "${POSTGRES_USER:=postgres}"
: "${ONBOARDKIT_OWNER_PASSWORD:=localdev-owner-not-a-secret}"
: "${ONBOARDKIT_APP_PASSWORD:=localdev-not-a-secret}"
: "${ONBOARDKIT_PLATFORM_PASSWORD:=localdev-platform-not-a-secret}"
: "${ONBOARDKIT_VAULT_OWNER_PASSWORD:=localdev-vault-owner-not-a-secret}"
: "${ONBOARDKIT_VAULT_APP_PASSWORD:=localdev-not-a-secret}"

psql_admin() {
  psql -v ON_ERROR_STOP=1 --no-psqlrc --username "$POSTGRES_USER" "$@"
}

psql_admin --dbname postgres \
  -v owner_pw="$ONBOARDKIT_OWNER_PASSWORD" \
  -v app_pw="$ONBOARDKIT_APP_PASSWORD" \
  -v platform_pw="$ONBOARDKIT_PLATFORM_PASSWORD" \
  -v vault_owner_pw="$ONBOARDKIT_VAULT_OWNER_PASSWORD" \
  -v vault_app_pw="$ONBOARDKIT_VAULT_APP_PASSWORD" <<'SQL'
-- Roles (create if missing, then always reset attributes and password).
SELECT format('CREATE ROLE %I', r) FROM unnest(ARRAY[
  'onboardkit_owner', 'onboardkit_app', 'onboardkit_platform',
  'onboardkit_vault_owner', 'onboardkit_vault_app']) AS r
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r)
\gexec

SELECT format('ALTER ROLE onboardkit_owner       LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'owner_pw') \gexec
SELECT format('ALTER ROLE onboardkit_app         LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'app_pw') \gexec
SELECT format('ALTER ROLE onboardkit_platform    LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS   PASSWORD %L', :'platform_pw') \gexec
SELECT format('ALTER ROLE onboardkit_vault_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'vault_owner_pw') \gexec
SELECT format('ALTER ROLE onboardkit_vault_app   LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'vault_app_pw') \gexec

-- Databases.
SELECT 'CREATE DATABASE onboardkit OWNER onboardkit_owner'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'onboardkit') \gexec
SELECT 'CREATE DATABASE onboardkit_vault OWNER onboardkit_vault_owner'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'onboardkit_vault') \gexec
-- DBOS Transact system tables (ADR-0005). Default DBOS name is <app db>_dbos_sys. Not tenant-scoped;
-- workflow inputs/outputs carry ids only (coordination.md).
SELECT 'CREATE DATABASE onboardkit_dbos_sys OWNER onboardkit_app'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'onboardkit_dbos_sys') \gexec

-- Connect privileges: nothing is reachable by PUBLIC; the vault DB is reachable only by vault roles.
REVOKE ALL ON DATABASE onboardkit          FROM PUBLIC;
REVOKE ALL ON DATABASE onboardkit_vault    FROM PUBLIC;
REVOKE ALL ON DATABASE onboardkit_dbos_sys FROM PUBLIC;
GRANT CONNECT ON DATABASE onboardkit          TO onboardkit_owner, onboardkit_app, onboardkit_platform;
GRANT CONNECT ON DATABASE onboardkit_vault    TO onboardkit_vault_owner, onboardkit_vault_app;
GRANT CONNECT ON DATABASE onboardkit_dbos_sys TO onboardkit_app;

-- The core migration (run as onboardkit_owner) transfers the SECURITY DEFINER function
-- resolve_vendor_ref to the BYPASSRLS platform role (schema.sql); ALTER ... OWNER TO needs membership.
-- The owner already owns every core table, so this widens nothing material (coordination.md, Core/API).
GRANT onboardkit_platform TO onboardkit_owner;
SQL

# Runtime roles need USAGE on the public schema; object grants come from the migrations (schema.sql).
psql_admin --dbname onboardkit <<'SQL'
GRANT USAGE ON SCHEMA public TO onboardkit_app, onboardkit_platform;
SQL
psql_admin --dbname onboardkit_vault <<'SQL'
GRANT USAGE ON SCHEMA public TO onboardkit_vault_app;
SQL

echo "onboardkit: roles and databases ready"
