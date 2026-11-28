# OnboardKit developer entry points. CI calls these same targets so local and CI stay identical.
# Override tool paths if needed:  make test UV=/path/to/uv
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

UV        ?= uv
PNPM      ?= npx --yes pnpm@9.15.0
COMPOSE   ?= docker compose
SPECTRAL  ?= npx --yes @stoplight/spectral-cli@6.17.1
K6        ?= k6
SYFT      ?= syft

PY_PACKAGES := onboardkit_policy onboardkit_core onboardkit_providers onboardkit_agents \
               onboardkit_api onboardkit_worker onboardkit_vault onboardkit_fetcher
IMAGES      := api worker vault fetcher mockserver web
WEB_DIR     := apps/web
E2E_DIR     := tests/e2e
LOAD_SCRIPT ?= tests/load/smoke.js
SBOM_DIR    := sbom

export E2E_BASE_URL ?= http://localhost:3000
export API_URL      ?= http://localhost:8000

.PHONY: help
help: ## List targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- local stack
.PHONY: dev down logs ps
dev: ## Build and start the full stack (postgres, redis, otel, mockserver, vault, fetcher, api, worker, web)
	$(COMPOSE) up --build --wait --wait-timeout 600
	@echo "web http://localhost:3000 | api http://localhost:8000 | mock vendors http://localhost:8900"

down: ## Stop the stack and delete its volumes (synthetic data only)
	$(COMPOSE) down --volumes --remove-orphans

logs: ## Follow logs for all services
	$(COMPOSE) logs --follow --tail=100

ps: ## Show service status and health
	$(COMPOSE) ps

# ---------------------------------------------------------------- python
.PHONY: sync lock-check test test-integration coverage-gates coverage-gate-worker
sync: ## Install the uv workspace (all members + dev tools)
	$(UV) sync --all-packages --frozen

lock-check: ## Fail if uv.lock is out of date with the pyproject files
	$(UV) lock --check

test: ## Unit tests (no Postgres/Redis needed)
	$(UV) run pytest

test-integration: ## Integration tests (needs Postgres + Redis: make dev, or CI service containers)
	$(UV) run pytest -m integration

coverage-gates: ## Standards §2 (unit job): policy engine 100% branch coverage; vault >= 85%
	$(UV) run pytest packages/policy --cov=onboardkit_policy --cov-branch --cov-report=term-missing --cov-fail-under=100
	$(UV) run pytest services/vault --cov=onboardkit_vault --cov-branch --cov-report=term-missing --cov-fail-under=85

# The worker's Postgres adapter (SqlCaseStore) is exercised only by its integration test, so the worker gate
# runs unit + integration together in the CI integration job (needs a migrated DATABASE_URL).
coverage-gate-worker: ## Standards §2 (integration job): worker >= 85% branch coverage, unit + integration
	$(UV) run pytest services/worker -m "integration or not integration" --cov=onboardkit_worker --cov-branch --cov-report=term-missing --cov-fail-under=85

# ---------------------------------------------------------------- lint / types / contracts
.PHONY: lint fmt typecheck typecheck-py contracts-lint schemas-check validate-packs
lint: ## ruff format check + ruff lint + OpenAPI lint
	$(UV) run ruff format --check .
	$(UV) run ruff check .
	$(MAKE) contracts-lint

fmt: ## Auto-format Python
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

PY_DIRS := packages/policy packages/core packages/providers packages/agents \
           services/api services/worker services/vault services/fetcher infra \
           tests/contract tests/e2e/scripts

typecheck-py: ## mypy --strict on src + tests, one run per member (each tests/ dir has its own conftest.py)
	@for d in $(PY_DIRS); do echo "mypy $$d"; $(UV) run mypy $$d; done

typecheck: typecheck-py ## mypy --strict on every workspace member (+ tsc via the web app when present)
	@if [ -f $(WEB_DIR)/package.json ]; then cd $(WEB_DIR) && $(PNPM) run typecheck; fi

contracts-lint: ## Spectral lint of the OpenAPI contract
	$(SPECTRAL) lint packages/contracts/openapi.yaml --ruleset packages/contracts/.spectral.yaml --fail-severity error

schemas-check: ## Every contract JSON Schema is a valid Draft 2020-12 schema
	$(UV) run python -c "import glob, json, sys; from jsonschema import Draft202012Validator as V; fs = sorted(glob.glob('packages/contracts/**/*.schema.json', recursive=True)); [V.check_schema(json.load(open(f))) for f in fs]; sys.stdout.write(f'{len(fs)} schemas valid\n')"

validate-packs: schemas-check ## Validate packs/ and tenants/ against the pack schemas + guardrails (Policy lane CLI)
	$(UV) run python -m onboardkit_policy validate --packs-dir packs --tenants-dir tenants

# ---------------------------------------------------------------- web
.PHONY: web-install web-check
web-install: ## Install web dependencies (frozen lockfile)
	cd $(WEB_DIR) && $(PNPM) install --frozen-lockfile

web-check: web-install ## Web lint, typecheck, unit tests, build
	cd $(WEB_DIR) && $(PNPM) run check:api && $(PNPM) run lint && $(PNPM) run typecheck && $(PNPM) run test && $(PNPM) run build

# ---------------------------------------------------------------- journeys / load
.PHONY: e2e-install e2e e2e-typecheck load
e2e-install: ## Install Playwright deps + Chromium (CI adds --with-deps)
	cd $(E2E_DIR) && $(PNPM) install --frozen-lockfile && $(PNPM) exec playwright install $(PLAYWRIGHT_INSTALL_FLAGS) chromium

e2e: ## Playwright journeys against a running stack (make dev first)
	cd $(E2E_DIR) && $(PNPM) exec playwright test

e2e-typecheck: ## tsc --strict on the Playwright journeys (no stack needed)
	cd $(E2E_DIR) && $(PNPM) install --frozen-lockfile && $(PNPM) run typecheck

load: ## k6 smoke (100 sessions; SLO thresholds live in the script) against a running stack
	mkdir -p tests/load/results
	$(K6) run --summary-export tests/load/results/smoke-summary.json $(LOAD_SCRIPT)

.PHONY: contract contract-memory audit-verify logs-pii-check
contract: ## Schemathesis contract run against the running api (API_URL); report in tests/contract/reports
	UV=$(UV) tests/contract/run.sh

contract-memory: ## Same Schemathesis suite against an in-process api with in-memory fakes (no Docker)
	UV=$(UV) tests/contract/run.sh --memory

audit-verify: ## Verify the default tenant's hash-chained audit log inside the running api container
	$(COMPOSE) exec -T api python - < tests/e2e/scripts/verify_audit_chain.py

# Synthetic sentinels typed by the J1 journey (tests/e2e/support/j1.ts) and the k6 script; none may reach logs.
PII_SENTINELS := maya.e2e-j1@example.test|It's just me|farmers market|handmade synthetic widgets
logs-pii-check: ## Fail if any synthetic PII sentinel appears in the application service logs
	@if $(COMPOSE) logs --no-color api worker vault fetcher mockserver web | grep -E -i -- "$(PII_SENTINELS)"; then \
	  echo "PII sentinel found in service logs (see lines above)" >&2; exit 1; \
	else echo "no PII sentinels in service logs"; fi

# ---------------------------------------------------------------- supply chain
.PHONY: sbom
sbom: ## CycloneDX SBOMs for the source tree and every local image (needs syft; run make dev first for images)
	mkdir -p $(SBOM_DIR)
	$(SYFT) scan dir:. --exclude ./reference-prototype --exclude './**/node_modules' -o cyclonedx-json=$(SBOM_DIR)/source.cdx.json
	@for i in $(IMAGES); do \
	  if docker image inspect onboardkit/$$i:local >/dev/null 2>&1; then \
	    $(SYFT) scan onboardkit/$$i:local -o cyclonedx-json=$(SBOM_DIR)/$$i.cdx.json; \
	  else echo "sbom: skipping onboardkit/$$i:local (not built)"; fi; \
	done
