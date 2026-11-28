"""`python -m onboardkit_fetcher` -> uvicorn on :8200 (override with PORT)."""

from __future__ import annotations

import os

import uvicorn

from onboardkit_fetcher.app import create_app


def main() -> None:
    uvicorn.run(
        create_app(),
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104 - container port
        port=int(os.environ.get("PORT", "8200")),
        access_log=False,  # access logs would carry nothing useful and risk query strings
    )


if __name__ == "__main__":
    main()
