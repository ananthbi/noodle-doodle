"""Print one fresh anonymous merchant session token (for tests/contract/run.sh). Never logs it.

python tests/contract/mint_token.py http://localhost:8000   # a running api
python tests/contract/mint_token.py --memory                # memory_app (in-process fakes)
"""

from __future__ import annotations

import asyncio
import sys
import uuid

import httpx


async def mint(base_url: str, transport: httpx.AsyncBaseTransport | None) -> str:
    async with httpx.AsyncClient(transport=transport, base_url=base_url, timeout=10) as client:
        resp = await client.post(
            "/v1/sessions",
            headers={"Idempotency-Key": f"contract-run-{uuid.uuid4()}"},
            json={"locale": "en-US"},
        )
        resp.raise_for_status()
        token: str = resp.json()["session_token"]
        return token


def main(argv: list[str]) -> int:
    target = argv[1] if len(argv) > 1 else "http://localhost:8000"
    if target == "--memory":
        from memory_app import app

        token = asyncio.run(mint("http://api.test", httpx.ASGITransport(app=app)))
    else:
        token = asyncio.run(mint(target.rstrip("/"), None))
    sys.stdout.write(token)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
