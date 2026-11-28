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

SCHEMATHESIS_VERSION="${SCHEMATHESIS_VERSION:-4.34.4}"
HTTPX_VERSION="${HTTPX_VERSION:-0.29.0}"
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
  # Needs the workspace env (onboardkit_api). Session JWTs use the dev SESSION_JWT_SECRET, so a token minted in
  # another process is accepted by the app Schemathesis loads; in-process api logs go to stdout before the token.
  export ENV=test
  SESSION_TOKEN="$("$UV" run python "$here/mint_token.py" --memory | tail -n 1)"
  export SESSION_TOKEN
  exec "$UV" run --with "schemathesis==$SCHEMATHESIS_VERSION" "${st_args[@]}" --app memory_app:app --url http://api.test
fi

API_URL="${API_URL:-http://localhost:8000}"
SESSION_TOKEN="$("$UV" run --no-project --with "httpx==$HTTPX_VERSION" python "$here/mint_token.py" "$API_URL")"
export SESSION_TOKEN
exec "$UV" run --no-project --with "schemathesis==$SCHEMATHESIS_VERSION" "${st_args[@]}" --url "${API_URL%/}"
