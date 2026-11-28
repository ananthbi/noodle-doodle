"""Read and JSON-Schema-validate packs, overlays and proposals. The only module doing file I/O.

Layout::

    packs/policy.yaml  packs/integrations.yaml  packs/regions/<id>.yaml
    packs/industries/<id>.yaml  packs/segments/<id>.yaml  packs/proposals/<id>.yaml
    tenants/<tenant_id>/overlay.yaml
"""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any, Literal

import yaml
from jsonschema import Draft202012Validator
from pydantic import Field
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from .bundle import Bundle, make_bundle
from .errors import PackValidationError, PolicyError
from .models import Frozen
from .overlay import TenantOverlay, apply_overlay

SCHEMA_SUBDIR = Path("packages") / "contracts" / "packs"
_PACK_KINDS = (("regions", "region"), ("industries", "industry"), ("segments", "segment"))


def find_schemas_dir(*anchors: Path) -> Path:
    """Locate ``packages/contracts/packs`` by walking up from the anchors, then from this file."""
    for anchor in (*anchors, Path(__file__).resolve()):
        for parent in (anchor, *anchor.parents):
            candidate = parent / SCHEMA_SUBDIR
            if (candidate / "common.schema.json").is_file():
                return candidate
    raise PolicyError("pack JSON Schemas not found (expected packages/contracts/packs)")


class SchemaSet:
    """Pack schemas resolved through a ``referencing`` registry keyed by ``$id``."""

    def __init__(self, schemas: dict[str, dict[str, Any]]) -> None:
        resources = [
            (s["$id"], Resource.from_contents(s, default_specification=DRAFT202012))
            for s in schemas.values()
        ]
        registry: Registry[Any] = Registry().with_resources(resources)
        self._validators = {
            name: Draft202012Validator(
                schema, registry=registry, format_checker=Draft202012Validator.FORMAT_CHECKER
            )
            for name, schema in schemas.items()
        }

    def errors(self, name: str, instance: Any, where: str) -> list[str]:
        found = self._validators[name].iter_errors(instance)
        return [
            f"{where}: {'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
            for e in sorted(found, key=lambda e: [str(p) for p in e.absolute_path])
        ]


@functools.cache
def load_schemas(schemas_dir: Path) -> SchemaSet:
    files = sorted(schemas_dir.glob("*.schema.json"))
    return SchemaSet(
        {f.name.removesuffix(".schema.json"): json.loads(f.read_text("utf-8")) for f in files}
    )


def _read_yaml(path: Path, errors: list[str]) -> Any:
    if not path.is_file():
        errors.append(f"{path}: missing")
        return None
    try:
        data = yaml.safe_load(path.read_text("utf-8"))
    except yaml.YAMLError as exc:
        errors.append(f"{path}: invalid YAML ({exc.__class__.__name__})")
        return None
    if data is None:
        errors.append(f"{path}: empty")
    return data


def _read_validated(path: Path, schema: str, schemas: SchemaSet, errors: list[str]) -> Any:
    data = _read_yaml(path, errors)
    if data is None:
        return None
    found = schemas.errors(schema, data, str(path))
    errors += found
    return None if found else data


def _schemas_for(packs_dir: Path, schemas_dir: Path | None) -> SchemaSet:
    return load_schemas(schemas_dir or find_schemas_dir(packs_dir.resolve()))


def read_baseline_document(packs_dir: Path, schemas: SchemaSet) -> dict[str, Any]:
    errors: list[str] = []
    doc: dict[str, Any] = {"regions": {}, "industries": {}, "segments": {}}
    doc["policy"] = _read_validated(packs_dir / "policy.yaml", "policy", schemas, errors)
    catalog = _read_validated(packs_dir / "integrations.yaml", "integrations", schemas, errors)
    doc["integrations"] = catalog["integrations"] if catalog else []
    for kind, schema in _PACK_KINDS:
        for path in sorted((packs_dir / kind).glob("*.yaml")):
            pack = _read_validated(path, schema, schemas, errors)
            if pack is None:
                continue
            if pack["id"] != path.stem:
                errors.append(f"{path}: id '{pack['id']}' must match the file name")
            doc[kind][pack["id"]] = pack
    if errors:
        raise PackValidationError(errors)
    return doc


def read_overlay(tenant_dir: Path, schemas: SchemaSet) -> TenantOverlay:
    errors: list[str] = []
    data = _read_validated(tenant_dir / "overlay.yaml", "tenant-overlay", schemas, errors)
    if data is not None and data["tenant_id"] != tenant_dir.name:
        errors.append(f"{tenant_dir}: tenant_id '{data['tenant_id']}' must match the directory")
    if errors:
        raise PackValidationError(errors)
    return TenantOverlay.model_validate(data)


def load_bundle(
    packs_dir: Path | str, tenant_dir: Path | str | None = None, *, schemas_dir: Path | None = None
) -> Bundle:
    """Load the platform baseline and optionally apply one tenant overlay (guardrails enforced)."""
    packs = Path(packs_dir)
    schemas = _schemas_for(packs, schemas_dir)
    base = make_bundle(read_baseline_document(packs, schemas))
    if tenant_dir is None:
        return base
    return apply_overlay(base, read_overlay(Path(tenant_dir), schemas))


class ProposalTarget(Frozen):
    scope: Literal["platform", "tenant"]
    tenant_id: str | None = None


class Proposal(Frozen):
    schema_version: Literal[1] = 1
    id: str
    title: str
    description: str | None = None
    author: str
    target: ProposalTarget
    changes: dict[str, Any] = Field(default_factory=dict)
    new_packs: dict[str, Any] = Field(default_factory=dict)


def read_proposal(path: Path, schemas: SchemaSet) -> Proposal:
    errors: list[str] = []
    data = _read_validated(path, "proposal", schemas, errors)
    if data is not None and data["id"] != path.stem:
        errors.append(f"{path}: id '{data['id']}' must match the file name")
    if errors:
        raise PackValidationError(errors)
    return Proposal.model_validate(data)
