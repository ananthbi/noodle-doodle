"""``python -m onboardkit_policy validate``: schema, cross-field and guardrail checks for CI.

Validates the platform baseline, every tenant overlay (guardrails enforced) and every proposal
(guardrail findings reported as flags; proposals are simulation-only). Exit code 1 on any error.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from .bundle import Bundle, make_bundle
from .errors import PolicyError
from .loader import (
    find_schemas_dir,
    load_schemas,
    read_baseline_document,
    read_overlay,
    read_proposal,
)
from .overlay import apply_overlay, apply_proposal


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m onboardkit_policy")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="validate packs, tenant overlays and proposals")
    validate.add_argument(
        "--packs-dir", type=Path, default=Path(os.environ.get("PACKS_DIR", "packs"))
    )
    validate.add_argument(
        "--tenants-dir", type=Path, default=Path(os.environ.get("TENANTS_DIR", "tenants"))
    )
    validate.add_argument("--schemas-dir", type=Path, default=None)
    return parser


def validate(
    packs_dir: Path, tenants_dir: Path, schemas_dir: Path | None, out: TextIO
) -> list[str]:
    """Returns error lines; writes progress lines to ``out``."""
    schemas = load_schemas(schemas_dir or find_schemas_dir(packs_dir.resolve()))
    try:
        baseline = make_bundle(read_baseline_document(packs_dir, schemas))
    except PolicyError as exc:
        return [f"baseline: {exc}"]
    out.write(f"ok baseline {baseline.version}\n")
    bundles: dict[str | None, Bundle] = {None: baseline}
    errors: list[str] = []
    tenant_dirs = (
        sorted(p for p in tenants_dir.iterdir() if p.is_dir()) if tenants_dir.is_dir() else []
    )
    for tenant_dir in tenant_dirs:
        try:
            bundle = apply_overlay(baseline, read_overlay(tenant_dir, schemas))
        except PolicyError as exc:
            errors.append(f"tenant {tenant_dir.name}: {exc}")
            continue
        bundles[bundle.tenant_id] = bundle
        out.write(f"ok tenant {tenant_dir.name} {bundle.version}\n")
    for path in sorted((packs_dir / "proposals").glob("*.yaml")):
        try:
            proposal = read_proposal(path, schemas)
            base = bundles.get(proposal.target.tenant_id)
            if base is None:
                raise PolicyError(f"unknown target tenant {proposal.target.tenant_id}")
            candidate, flags = apply_proposal(base, proposal.new_packs, proposal.changes)
        except PolicyError as exc:
            errors.append(f"proposal {path.stem}: {exc}")
            continue
        flag_text = ", ".join(sorted({v.code for v in flags})) or "none"
        out.write(f"ok proposal {proposal.id} {candidate.version} guardrail_flags={flag_text}\n")
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    errors = validate(args.packs_dir, args.tenants_dir, args.schemas_dir, sys.stdout)
    for line in errors:
        sys.stderr.write(f"error: {line}\n")
    return 1 if errors else 0
