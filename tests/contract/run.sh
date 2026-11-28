#!/usr/bin/env bash
# Schemathesis contract run (QA Q-1): property-based requests generated from packages/contracts/openapi.yaml,
# checking the api's responses against the contract (5xx-free, status codes, content types, headers incl. Allow,
# response schemas, negative data rejected). Settings: tests/contract/schemathesis.toml.
#
#   tests/contract/run.sh            # against a running stack (API_URL, default http://localhost:8000): CI gate
#   tests/contract/run.sh --memory   # in-process api with in-memory fakes (no Docker): quick local loop
#
# Schemathesis is not in uv.lock (coordination.md, Contracts); each run pulls a pinned version with `uv run --with`.
# Auth: one fresh anonymous merchant session per run (mint_token.py), exported as SESSION_TOKEN for the
# sessionBearer scheme and never printed. Report: tests/contract/reports/junit-*.xml.
set -euo pipefail

SCHEMATHESIS_VERSION="${SCHEMATHESIS_VERSION:-4.33.4}"
HTTPX_VERSION="${HTTPX_VERSION:-0.28.1}"
UV="${UV:-uv}"
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
report_dir="$here/reports"
mkdir -p "$report_dir"
cd "$root"
export PYTHONPATH="$here${PYTHONPATH:+:$PYTHONPATH}"

st_args=(schemathesis --config-file "$here/schemathesis.toml" run packages/contracts/openapi.yaml
  --report junit --report-dir "$report_dir")

if [[ "${1:-}" == "--memory" ]]; then
  # Serve memory_app (in-memory fakes) on a local port, then run the same URL-mode suite as CI. Session JWTs
  # use the dev SESSION_JWT_SECRET. (Schemathesis 4.33.x has no in-process --app option.)
  export ENV=test
  port="${MEMORY_PORT:-18765}"
  "$UV" run uvicorn memory_app:app --app-dir "$here" --host 127.0.0.1 --port "$port" --log-level warning &
  server_pid=$!
  trap 'kill "$server_pid" 2>/dev/null || true' EXIT
  for _ in $(seq 1 50); do
    curl --silent --fail "http://127.0.0.1:${port}/healthz" > /dev/null && break
    sleep 0.2
  done
  API_URL="http://127.0.0.1:${port}"
  SESSION_TOKEN="$("$UV" run --no-project --with "httpx==$HTTPX_VERSION" python "$here/mint_token.py" "$API_URL")"
  export SESSION_TOKEN
  "$UV" run --no-project --with "schemathesis==$SCHEMATHESIS_VERSION" "${st_args[@]}" --url "$API_URL"
  exit $?
fi

API_URL="${API_URL:-http://localhost:8000}"
SESSION_TOKEN="$("$UV" run --no-project --with "httpx==$HTTPX_VERSION" python "$here/mint_token.py" "$API_URL")"
export SESSION_TOKEN
exec "$UV" run --no-project --with "schemathesis==$SCHEMATHESIS_VERSION" "${st_args[@]}" --url "${API_URL%/}"
