"""Verify the default tenant's hash-chained audit log after J1 (M1 exit criterion).

Runs inside the api container, which already has onboardkit_core and the runtime DATABASE_URL:

    docker compose exec -T api python - < tests/e2e/scripts/verify_audit_chain.py

Exits 0 when the chain verifies and has entries, else 1. Prints counts only, never entry content.
"""

from __future__ import annotations

import asyncio
import os
import sys

from onboardkit_core.audit import verify_tenant_chain
from onboardkit_core.db import create_engine, create_sessionmaker, tenant_session
from onboardkit_core.settings import get_settings


async def main() -> int:
    tenant_id = os.environ.get("AUDIT_TENANT_ID", "ten_default")
    engine = create_engine(get_settings().database_url)
    try:
        async with tenant_session(create_sessionmaker(engine), tenant_id) as session:
            result = await verify_tenant_chain(session, tenant_id)
    finally:
        await engine.dispose()
    sys.stdout.write(
        f"audit chain tenant={tenant_id} ok={result.ok} checked={result.checked} "
        f"broken_at_seq={result.broken_at_seq} reason={result.reason}\n"
    )
    return 0 if result.ok and result.checked > 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
