"""`python -m onboardkit_core.migrate [upgrade|downgrade] [revision]`: run core migrations without
an ini file.

Reads MIGRATIONS_DATABASE_URL (owner role) or DATABASE_URL. Used by compose/CI and the deploy
release step.
"""

from __future__ import annotations

import sys

from alembic import command
from alembic.config import Config


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", "onboardkit_core:migrations")
    cfg.set_main_option("path_separator", "os")
    return cfg


def main(argv: list[str]) -> int:
    action = argv[0] if argv else "upgrade"
    revision = argv[1] if len(argv) > 1 else ("head" if action == "upgrade" else "-1")
    cfg = alembic_config()
    if action == "upgrade":
        command.upgrade(cfg, revision)
    elif action == "downgrade":
        command.downgrade(cfg, revision)
    else:
        sys.stderr.write(
            "usage: python -m onboardkit_core.migrate [upgrade|downgrade] [revision]\n"
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
