"""`python -m onboardkit_vault [serve|migrate]`.

* serve (default): uvicorn on :8100 (HOST/PORT override).
* migrate: `alembic upgrade head` for the vault DB (MIGRATIONS_VAULT_DATABASE_URL, else
  VAULT_DATABASE_URL); same as `infra/docker/migrate.sh /app/services/vault`.
"""

from __future__ import annotations

import os
import sys

import uvicorn


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else "serve"
    if command == "migrate":
        from onboardkit_vault.migrate import upgrade_head

        upgrade_head()
        return
    if command != "serve":
        raise SystemExit(f"unknown command: {command} (expected serve|migrate)")
    uvicorn.run(
        "onboardkit_vault.main:app",
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104 - container port
        port=int(os.environ.get("PORT", "8100")),
        access_log=False,
    )


if __name__ == "__main__":
    main()
