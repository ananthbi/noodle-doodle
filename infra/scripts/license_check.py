"""Dependency license gate (standards §2.6). Stdlib only; run in CI by .github/workflows/ci.yml.

Inputs are the JSON reports of `pip-licenses --format=json` and `pnpm licenses list --prod --json`.
Fails (exit 1) on strong copyleft or source-available licenses that are incompatible with shipping
OnboardKit as a hosted service: GPL, AGPL, SSPL, BUSL, Commons Clause. LGPL/MPL are allowed.

Usage:
    python infra/scripts/license_check.py --pip pip-licenses.json [--pnpm pnpm-licenses.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

DENY = re.compile(
    r"(?<!L)GPL"  # GPL, AGPL, GPLv3 ... but not LGPL
    r"|(?<!Lesser )(?<!Library )General Public License"  # classifier spelling; LGPL excluded
    r"|Affero"
    r"|SSPL|Server Side Public License"
    r"|BUSL|Business Source License"
    r"|Commons Clause",
    re.IGNORECASE,
)

# Package name -> justification. Each exception needs a reviewer's sign-off in the PR.
ALLOWED: dict[str, str] = {}


def _pip_entries(path: Path) -> list[tuple[str, str]]:
    data: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return [(str(row.get("Name", "?")), str(row.get("License", ""))) for row in data]


def _pnpm_entries(path: Path) -> list[tuple[str, str]]:
    data: dict[str, list[dict[str, Any]]] = json.loads(path.read_text(encoding="utf-8"))
    return [
        (str(pkg.get("name", "?")), license_id) for license_id, pkgs in data.items() for pkg in pkgs
    ]


def violations(entries: list[tuple[str, str]]) -> list[str]:
    return [
        f"{name}: {license_text}"
        for name, license_text in entries
        if name not in ALLOWED and DENY.search(license_text)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pip", type=Path, help="pip-licenses --format=json output")
    parser.add_argument("--pnpm", type=Path, help="pnpm licenses list --prod --json output")
    args = parser.parse_args(argv)

    entries: list[tuple[str, str]] = []
    if args.pip:
        entries += _pip_entries(args.pip)
    if args.pnpm:
        entries += _pnpm_entries(args.pnpm)
    if not entries:
        sys.stderr.write("license_check: no packages to check\n")
        return 1

    bad = violations(entries)
    for line in bad:
        sys.stderr.write(f"license_check: denied license: {line}\n")
    sys.stdout.write(f"license_check: {len(entries)} packages checked, {len(bad)} denied\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
