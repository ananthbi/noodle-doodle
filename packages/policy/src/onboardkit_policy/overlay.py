"""Tenant overlays and proposals: explicit list operators + guardrails (ADR-0002 layering). Pure.

Patch rules (``overlay-patch.schema.json``):
- scalars and map entries replace the base value; nested maps merge recursively;
- every list changes only through ``{add, remove}`` or ``{replace}``; a bare list is an error;
- integrations (keyed by ``id``) and conditions (keyed by ``code``) take full entries for
  add/replace and keys for remove;
- patching a region, country, industry or segment that does not exist is an error.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from .bundle import Bundle, make_bundle
from .errors import GuardrailError, GuardrailViolation, OverlayError
from .guardrails import guardrail_violations
from .models import Frozen

KEYED_LISTS: dict[str, str] = {
    "integrations": "id",
    "tier2_conditions": "code",
    "post_review_conditions": "code",
}
# Maps whose entries may be created by a patch. Everything else is a fixed target.
OPEN_MAPS = frozenset({"signal_weights", "documents", "segment_checks", "decision_templates"})
# Map entries that are whole values (replaced, not merged).
WHOLE_ENTRY_MAPS = frozenset({"decision_templates"})
_LIST_OPS = frozenset({"add", "remove", "replace"})


class Approval(Frozen):
    approved_by: str = Field(min_length=1, max_length=200)
    approved_at: datetime
    reference: str = Field(min_length=1, max_length=500)


class TenantOverlay(Frozen):
    schema_version: Literal[1] = 1
    tenant_id: str = Field(pattern=r"^ten_[a-z0-9-]+$")
    platform_approved: bool = False
    approval: Approval | None = None
    overrides: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _approval_required(self) -> TenantOverlay:
        if self.platform_approved and self.approval is None:
            raise ValueError("platform_approved: true requires an approval record")
        return self


def _list_op(base: list[Any], op: Any, path: str, key: str | None) -> list[Any]:
    if not isinstance(op, Mapping) or not op or set(op) - _LIST_OPS:
        raise OverlayError([f"{path}: lists change only via {{add|remove|replace}}"])
    if "replace" in op:
        if len(op) > 1:
            raise OverlayError([f"{path}: replace cannot be combined with add/remove"])
        return list(copy.deepcopy(op["replace"]))

    def ident(item: Any) -> Any:
        return item[key] if key is not None else item

    out = list(base)
    current = [ident(i) for i in out]
    for victim in op.get("remove", []):
        if victim not in current:
            raise OverlayError([f"{path}: cannot remove '{victim}': not present"])
        idx = current.index(victim)
        del out[idx], current[idx]
    for item in op.get("add", []):
        if ident(item) in current:
            if key is not None:
                raise OverlayError([f"{path}: cannot add '{ident(item)}': already present"])
            continue
        out.append(copy.deepcopy(item))
        current.append(ident(item))
    return out


def _patch(
    base: dict[str, Any], patch: Mapping[str, Any], path: str, open_map: bool
) -> dict[str, Any]:
    out = dict(base)
    for name, value in patch.items():
        here = f"{path}.{name}" if path else name
        if isinstance(value, list):
            raise OverlayError([f"{here}: bare list; use {{add|remove|replace}}"])
        if name not in out and not open_map:
            raise OverlayError([f"{here}: unknown target (patches cannot create it)"])
        existing = out.get(name)
        parent = path.rsplit(".", 1)[-1]
        if isinstance(existing, list) or name in KEYED_LISTS or parent == "segment_checks":
            out[name] = _list_op(existing or [], value, here, KEYED_LISTS.get(name))
        elif isinstance(value, Mapping) and parent not in WHOLE_ENTRY_MAPS:
            if existing is not None and not isinstance(existing, dict):
                raise OverlayError([f"{here}: cannot patch a scalar with a mapping"])
            out[name] = _patch(existing or {}, value, here, name in OPEN_MAPS)
        else:
            out[name] = copy.deepcopy(value)
    return out


def patch_document(document: Mapping[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a patch to a canonical bundle document; returns a new document."""
    return _patch(copy.deepcopy(dict(document)), overrides, "", open_map=False)


def apply_overlay(base: Bundle, overlay: TenantOverlay) -> Bundle:
    """Compose a tenant bundle. ``GuardrailError`` if it loosens the baseline without approval."""
    candidate = make_bundle(
        patch_document(base.to_document(), overlay.overrides), overlay.tenant_id
    )
    violations = guardrail_violations(base, candidate)
    if violations and not overlay.platform_approved:
        raise GuardrailError(violations)
    return candidate


def apply_proposal(
    base: Bundle, new_packs: Mapping[str, Any], changes: Mapping[str, Any]
) -> tuple[Bundle, tuple[GuardrailViolation, ...]]:
    """Simulation only: add whole packs, then patch. Guardrail findings are reported, not enforced
    (a proposal becomes real only through an approved bot PR)."""
    doc = base.to_document()
    errors: list[str] = []
    for kind in ("regions", "industries"):
        for pack_id, pack in new_packs.get(kind, {}).items():
            if pack_id in doc[kind]:
                errors.append(f"new_packs.{kind}.{pack_id}: already exists")
            doc[kind][pack_id] = copy.deepcopy(pack)
    if errors:
        raise OverlayError(errors)
    candidate = make_bundle(patch_document(doc, changes), base.tenant_id)
    return candidate, guardrail_violations(base, candidate)
