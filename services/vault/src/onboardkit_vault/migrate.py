"""Programmatic migrations (no alembic.ini needed) and DDL statement splitting."""

from __future__ import annotations

import os
import re
from pathlib import Path

from alembic import command
from alembic.config import Config


def migration_url() -> str:
    url = os.environ.get("MIGRATIONS_VAULT_DATABASE_URL") or os.environ.get("VAULT_DATABASE_URL")
    if not url:
        raise RuntimeError("set MIGRATIONS_VAULT_DATABASE_URL or VAULT_DATABASE_URL")
    return url


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    return cfg


def upgrade_head() -> None:
    command.upgrade(alembic_config(), "head")


def split_sql(script: str) -> list[str]:
    """Split DDL on `;` keeping `$$...$$` bodies intact; drop `--` comments; collapse whitespace."""
    statements: list[str] = []
    current: list[str] = []
    in_dollar = False
    for line in script.splitlines():
        code = line if in_dollar else re.sub(r"--.*$", "", line)
        for part in re.split(r"(\$\$|;)", code):
            if part == "$$":
                in_dollar = not in_dollar
                current.append(part)
            elif part == ";" and not in_dollar:
                stmt = " ".join("".join(current).split())
                if stmt:
                    statements.append(stmt)
                current = []
            else:
                current.append(part)
        current.append("\n")
    tail = " ".join("".join(current).split())
    if tail:
        statements.append(tail)
    return statements
