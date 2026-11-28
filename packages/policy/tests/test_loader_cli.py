"""Pack loading, schema validation and the ``validate`` CLI."""

from __future__ import annotations

import io
import runpy
import shutil
from pathlib import Path

import pytest

from onboardkit_policy import GuardrailError, PackValidationError, PolicyError, load_bundle
from onboardkit_policy import loader as loader_mod
from onboardkit_policy.cli import main, validate
from onboardkit_policy.loader import find_schemas_dir, load_schemas, read_proposal


@pytest.fixture
def ws(tmp_path: Path, packs_dir: Path, tenants_dir: Path) -> Path:
    """A writable copy of packs/ and tenants/."""
    shutil.copytree(packs_dir, tmp_path / "packs")
    shutil.copytree(tenants_dir, tmp_path / "tenants")
    return tmp_path


def run_validate(ws: Path) -> tuple[list[str], str]:
    out = io.StringIO()
    errors = validate(ws / "packs", ws / "tenants", None, out)
    return errors, out.getvalue()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


def test_repo_packs_validate_cleanly(packs_dir: Path, tenants_dir: Path) -> None:
    out = io.StringIO()
    assert validate(packs_dir, tenants_dir, None, out) == []
    text = out.getvalue()
    assert "ok baseline 1.0.0+" in text
    assert "ok tenant ten_default" in text
    assert "ok proposal launch_uk" in text
    assert "guardrail_flags=region_added" in text
    assert "ok proposal launch_eu" in text
    assert "guardrail_flags=threshold_raised" in text


def test_find_schemas_dir(schemas_dir: Path, tmp_path: Path) -> None:
    assert find_schemas_dir(tmp_path) == schemas_dir


def test_find_schemas_dir_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(loader_mod, "SCHEMA_SUBDIR", Path("no") / "such" / "dir")
    with pytest.raises(PolicyError, match="not found"):
        find_schemas_dir(tmp_path)


def test_load_bundle_with_explicit_schemas_dir(ws: Path, schemas_dir: Path) -> None:
    bundle = load_bundle(ws / "packs", ws / "tenants" / "ten_default", schemas_dir=schemas_dir)
    assert bundle.tenant_id == "ten_default"


@pytest.mark.parametrize(
    ("relpath", "text", "message"),
    [
        ("packs/policy.yaml", None, "missing"),
        ("packs/integrations.yaml", None, "missing"),
        ("packs/industries/weapons.yaml", "id: [unclosed", "invalid YAML"),
        ("packs/industries/weapons.yaml", "", "empty"),
        (
            "packs/industries/weapons.yaml",
            "schema_version: 1\nid: weapons\n",
            "is a required property",
        ),
        ("packs/segments/smb.yaml", None, "no segment pack"),
    ],
)
def test_baseline_errors(ws: Path, relpath: str, text: str | None, message: str) -> None:
    path = ws / relpath
    if text is None:
        path.unlink()
    else:
        write(path, text)
    with pytest.raises(PackValidationError, match=message):
        load_bundle(ws / "packs")
    errors, _ = run_validate(ws)
    assert errors
    assert errors[0].startswith("baseline:")


def test_pack_id_must_match_file_name(ws: Path) -> None:
    src = ws / "packs" / "industries" / "weapons.yaml"
    src.rename(src.with_name("arms.yaml"))
    with pytest.raises(PackValidationError, match="must match the file name"):
        load_bundle(ws / "packs")


def test_tenant_errors_are_collected(ws: Path) -> None:
    write(
        ws / "tenants" / "ten_other" / "overlay.yaml",
        ("schema_version: 1\ntenant_id: ten_default\nplatform_approved: false\noverrides: {}\n"),
    )
    write(ws / "tenants" / "README.md", "not a tenant\n")
    errors, out = run_validate(ws)
    assert errors == [
        "tenant ten_other: invalid policy packs:\n"
        f"- {ws / 'tenants' / 'ten_other'}: tenant_id 'ten_default' must match the directory"
    ]
    assert "ok tenant ten_default" in out


def test_loosening_tenant_overlay_fails(ws: Path) -> None:
    write(
        ws / "tenants" / "ten_default" / "overlay.yaml",
        (
            "schema_version: 1\ntenant_id: ten_default\nplatform_approved: false\n"
            "overrides:\n  policy:\n    thresholds:\n      auto_approve_max: 50\n"
        ),
    )
    with pytest.raises(GuardrailError):
        load_bundle(ws / "packs", ws / "tenants" / "ten_default")
    errors, _ = run_validate(ws)
    assert len(errors) == 1
    assert "threshold_raised" in errors[0]


def test_overlay_bare_list_is_a_schema_error(ws: Path) -> None:
    write(
        ws / "tenants" / "ten_default" / "overlay.yaml",
        (
            "schema_version: 1\ntenant_id: ten_default\nplatform_approved: false\n"
            "overrides:\n  regions:\n    na:\n      base_checks: [identity]\n"
        ),
    )
    with pytest.raises(PackValidationError, match="base_checks"):
        load_bundle(ws / "packs", ws / "tenants" / "ten_default")


def test_missing_tenants_dir_is_fine(ws: Path) -> None:
    shutil.rmtree(ws / "tenants")
    errors, out = run_validate(ws)
    assert errors == []
    assert "ok tenant" not in out


def test_proposal_errors(ws: Path, schemas_dir: Path) -> None:
    proposals = ws / "packs" / "proposals"
    write(
        proposals / "tenant_change.yaml",
        (
            "schema_version: 1\nid: tenant_change\ntitle: t\nauthor: staff:x\n"
            "target: {scope: tenant, tenant_id: ten_default}\n"
            "changes: {policy: {review_sla_hours: 12}}\n"
        ),
    )
    write(
        proposals / "ghost_tenant.yaml",
        (
            "schema_version: 1\nid: ghost_tenant\ntitle: t\nauthor: staff:x\n"
            "target: {scope: tenant, tenant_id: ten_0190d3a0-0000-7000-8000-000000000000}\n"
            "changes: {policy: {review_sla_hours: 12}}\n"
        ),
    )
    write(
        proposals / "misnamed.yaml",
        (
            "schema_version: 1\nid: other_name\ntitle: t\nauthor: staff:x\n"
            "target: {scope: platform}\nchanges: {policy: {review_sla_hours: 12}}\n"
        ),
    )
    errors, out = run_validate(ws)
    assert "ok proposal tenant_change" in out
    assert any(e.startswith("proposal ghost_tenant: unknown target tenant") for e in errors)
    assert any(e.startswith("proposal misnamed:") and "file name" in e for e in errors)
    with pytest.raises(PackValidationError):
        read_proposal(proposals / "misnamed.yaml", load_schemas(schemas_dir))


def test_main_exit_codes(ws: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["validate", "--packs-dir", str(ws / "packs"), "--tenants-dir", str(ws / "tenants")]
    assert main(args) == 0
    (ws / "packs" / "policy.yaml").unlink()
    assert main(args) == 1
    assert "error: baseline:" in capsys.readouterr().err


def test_module_entry_point(
    packs_dir: Path, tenants_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sys.argv",
        [
            "onboardkit_policy",
            "validate",
            "--packs-dir",
            str(packs_dir),
            "--tenants-dir",
            str(tenants_dir),
        ],
    )
    with pytest.raises(SystemExit) as info:
        runpy.run_module("onboardkit_policy", run_name="__main__")
    assert info.value.code == 0
