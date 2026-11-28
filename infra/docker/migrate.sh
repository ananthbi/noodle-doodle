#!/bin/sh
# One-shot Alembic migration runner (compose `migrate` / `vault-migrate`, Fly release_command, CI).
#
# Usage: migrate.sh <dir containing alembic.ini>
#   e.g. migrate.sh /app/packages/core     (core DB, reads DATABASE_URL)
#        migrate.sh /app/services/vault    (vault DB, reads VAULT_DATABASE_URL)
#
# Migrations run as the schema-owner role, never the runtime role. If MIGRATIONS_DATABASE_URL /
# MIGRATIONS_VAULT_DATABASE_URL are set they replace DATABASE_URL / VAULT_DATABASE_URL for this
# process only, so the runtime services never see owner credentials.
set -eu

target="${1:?usage: migrate.sh <alembic project dir>}"

if [ -n "${MIGRATIONS_DATABASE_URL:-}" ]; then
  DATABASE_URL="$MIGRATIONS_DATABASE_URL"
  export DATABASE_URL
fi
if [ -n "${MIGRATIONS_VAULT_DATABASE_URL:-}" ]; then
  VAULT_DATABASE_URL="$MIGRATIONS_VAULT_DATABASE_URL"
  export VAULT_DATABASE_URL
fi

if [ ! -f "$target/alembic.ini" ]; then
  echo "migrate: $target/alembic.ini not found (owning lane has not shipped migrations yet)" >&2
  exit 1
fi

cd "$target"
# Fail closed: a misconfigured script/version location makes `upgrade head` a silent no-op.
heads="$(alembic heads)"
if [ -z "$heads" ]; then
  echo "migrate: Alembic found no revisions in $target (check script_location / version_locations)" >&2
  exit 1
fi
echo "migrate: alembic upgrade head in $target (heads: $heads)"
exec alembic upgrade head
