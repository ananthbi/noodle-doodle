"""DBOS application: registers ``onboarding_workflow`` and the ``onboarding`` queue, wires
adapters, serves
``/healthz`` on :8300.

The api enqueues with the DBOS client using the shared names in ``onboardkit_core.constants``::

    client.enqueue({"queue_name": ONBOARDING_QUEUE, "workflow_name": ONBOARDING_WORKFLOW,
                    "workflow_id": workflow_id_for_case(case_id)}, case_id, tenant_id)

and signals it with ``client.send(workflow_id_for_case(case_id), payload, topic)``.
"""

from __future__ import annotations

import asyncio
import os
from importlib.metadata import version
from typing import TYPE_CHECKING

from dbos import DBOS, DBOSConfig
from sqlalchemy.engine import make_url

from onboardkit_core.constants import (
    DBOS_APP_NAME,
    DEFAULT_TENANT_ID,
    ONBOARDING_QUEUE,
    ONBOARDING_WORKFLOW,
)
from onboardkit_worker.runtime import DbosRuntime
from onboardkit_worker.steps import Deps, OnboardingSteps
from onboardkit_worker.workflow import run_onboarding

if TYPE_CHECKING:
    from onboardkit_providers.factory import Capability

#: Max concurrent onboarding workflows per worker process (DBOS queue worker_concurrency).
#: Vendor capabilities the worker calls directly (threat model D4); see `amain`.
#: `kyb` = Middesk result reads (no PII is sent; the create goes through the vault forward).
WORKER_PROVIDER_NEEDS: frozenset[Capability] = frozenset({"kyc", "kyb", "payments"})
WORKER_CONCURRENCY = int(os.environ.get("WORKER_CONCURRENCY", "20"))
_deps: Deps | None = None


def configure(deps: Deps) -> None:
    global _deps
    _deps = deps


@DBOS.workflow(name=ONBOARDING_WORKFLOW)
async def onboarding_workflow(case_id: str, tenant_id: str = DEFAULT_TENANT_ID) -> str:
    """One durable workflow per case. Inputs are ids only (they are stored in DBOS system
    tables)."""
    if _deps is None:
        raise RuntimeError("worker dependencies not configured")
    steps = OnboardingSteps(_deps, tenant_id)
    return await run_onboarding(case_id, DbosRuntime(), steps, _deps.cfg)


async def register_queues() -> None:
    """DBOS 3.7 persists queue config in the system database, so this runs after
    ``DBOS.launch()``. The worker runs inside an event loop, where DBOS requires the async form
    (the sync ``register_queue`` raises RuntimeError there)."""
    await DBOS.register_queue_async(ONBOARDING_QUEUE, worker_concurrency=WORKER_CONCURRENCY)


def system_database_url(database_url: str) -> str:
    """DBOS system DB URL, identical to the api's DBOS client
    (``onboardkit_core.settings.Settings.effective_dbos_system_database_url``): the
    ``DBOS_SYSTEM_DATABASE_URL`` override, else ``<app db>_dbos_sys`` on the same server
    (infra creates ``onboardkit_dbos_sys``). DBOS swaps in its own psycopg driver."""
    override = os.environ.get("DBOS_SYSTEM_DATABASE_URL")
    if override:
        return override.replace("+asyncpg", "", 1)
    url = make_url(database_url).set(drivername="postgresql")
    return url.set(database=f"{url.database}_dbos_sys").render_as_string(hide_password=False)


def dbos_config(database_url: str) -> DBOSConfig:
    return {
        "name": DBOS_APP_NAME,
        "system_database_url": system_database_url(database_url),
        "application_version": os.environ.get("WORKER_APP_VERSION", version("onboardkit-worker")),
        "enable_otlp": bool(os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")),
    }


async def amain() -> None:  # pragma: no cover - process wiring, exercised by compose/E2E
    import redis.asyncio as aioredis
    import uvicorn

    from onboardkit_agents import LLMFactory
    from onboardkit_core.db import create_engine, create_sessionmaker
    from onboardkit_core.log import configure_logging
    from onboardkit_core.settings import get_settings
    from onboardkit_core.telemetry import setup_telemetry
    from onboardkit_providers.factory import build_providers
    from onboardkit_worker.adapters.bundles import FileBundleSource
    from onboardkit_worker.adapters.internal_http import FetcherClient, VaultClient
    from onboardkit_worker.adapters.sql_store import RedisPublisher, SqlCaseStore
    from onboardkit_worker.adapters.summary import AgentSummarizer
    from onboardkit_worker.adapters.system import CoreIds, UtcClock
    from onboardkit_worker.config import WorkerConfig
    from onboardkit_worker.health import create_health_app, mark_launched

    settings = get_settings()
    cfg = WorkerConfig.from_env()
    configure_logging("worker", settings.env)
    setup_telemetry("worker", settings.env, settings.otel_exporter_otlp_endpoint)
    # Per-target keys (fail fast if either is missing): the fetcher never holds a vault key, and
    # the worker's vault key is its own (the api's differs, threat model T-V1).
    fetcher_secret = settings.secret("fetcher_internal_secret")
    vault_secret = settings.secret("vault_worker_secret")
    engine = create_engine(settings.database_url, pool_size=settings.db_pool_size)
    redis = aioredis.from_url(settings.redis_url)
    # Least privilege (threat model D4): the worker calls Persona (KYC + KYB inquiries), Middesk
    # (result reads only) and PayPal (orders) directly; sanctions and the KYB create (which carry
    # PII) go through the vault forward, and webhooks arrive at the api.
    providers = build_providers(needs=WORKER_PROVIDER_NEEDS)
    store = SqlCaseStore(create_sessionmaker(engine), RedisPublisher(redis))
    bundles = FileBundleSource(cfg.packs_dir, cfg.tenants_dir)
    llm = LLMFactory.from_env()
    configure(
        Deps(
            store=store,
            fetcher=FetcherClient(settings.fetcher_url, fetcher_secret),
            vault=VaultClient(settings.vault_url, vault_secret),
            bundles=bundles,
            kyc=providers.kyc,
            payments=providers.payments,
            llm=llm,
            clock=UtcClock(),
            ids=CoreIds(),
            vendor_mode=settings.vendor_mode,
            cfg=cfg,
            kyb=providers.kyb,
            kyb_hosted=providers.kyb_hosted,
            # Advisory reviewer summary (FR-4.2 P1): same LLM factory (budget ledger, limiter).
            summarizer=AgentSummarizer(store, bundles, llm),
        )
    )
    DBOS(config=dbos_config(settings.database_url))
    DBOS.launch()  # recovers pending workflows (scale-to-zero wake, see README)
    await register_queues()
    mark_launched()
    # WORKER_HEALTH_HOST wins; else the image-wide HOST (Fly sets "::"); else all interfaces.
    host = os.environ.get("WORKER_HEALTH_HOST") or os.environ.get("HOST", "0.0.0.0")  # noqa: S104
    server = uvicorn.Server(
        uvicorn.Config(create_health_app(), host=host, port=cfg.health_port, log_level="warning")
    )
    try:
        await server.serve()
    finally:
        DBOS.destroy()
        await providers.aclose()
        await redis.aclose()
        await engine.dispose()


def main() -> None:  # pragma: no cover
    asyncio.run(amain())
