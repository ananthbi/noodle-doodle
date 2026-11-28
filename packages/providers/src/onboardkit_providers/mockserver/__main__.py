"""`python -m onboardkit_providers.mockserver` -> uvicorn on 0.0.0.0:8900 (override with PORT)."""

from __future__ import annotations

import os

import uvicorn

from onboardkit_providers.mockserver.app import create_app


def main() -> None:
    uvicorn.run(
        create_app(),
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104 - container port
        port=int(os.environ.get("PORT", "8900")),
    )


if __name__ == "__main__":
    main()
