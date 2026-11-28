"""ASGI entry point: `uvicorn onboardkit_api.main:app --host 0.0.0.0 --port 8000`."""

from __future__ import annotations

from onboardkit_api.app import create_app

app = create_app()
