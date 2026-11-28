"""ASGI entry point for the container: `uvicorn onboardkit_vault.main:app` (settings from env)."""

from __future__ import annotations

from onboardkit_vault.app import create_app

app = create_app()
