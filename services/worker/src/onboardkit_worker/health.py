"""Health endpoint on :8300 (compose/Fly checks). Liveness only; no case data, no dependencies
probed."""

from __future__ import annotations

from fastapi import FastAPI

_state = {"dbos_launched": False}


def mark_launched() -> None:
    _state["dbos_launched"] = True


def create_health_app() -> FastAPI:
    app = FastAPI(title="onboardkit-worker", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:
        return {"status": "ok", "service": "worker", "dbos_launched": _state["dbos_launched"]}

    return app
