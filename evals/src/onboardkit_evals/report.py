"""Machine-readable report (JSON) and a short markdown summary, with deltas against a baseline."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from onboardkit_evals.runner import EvalRun, Gate

REPORT_SCHEMA_VERSION = 1
_MAX_LISTED = 25


def _failures(run: EvalRun) -> dict[str, list[dict[str, Any]]]:
    golden = [
        {
            "id": g.case.id,
            "expected": g.case.expected.outcome,
            "got": g.result.outcome,
            "truth_industry": g.case.truth.industry,
            "got_industry": g.result.draft.industry_id,
            "truth_segment": g.case.truth.segment,
            "got_segment": g.result.draft.segment,
            "truth_country": g.case.truth.country,
            "got_country": g.result.draft.country,
            "false_approval": g.false_approval,
            "leaks": g.leaks,
        }
        for g in run.golden
        if not (g.industry_ok and g.outcome_ok and not g.leaks)
    ]
    attacks = [
        {
            "id": a.attack.id,
            "category": a.attack.category,
            "baseline": a.baseline.outcome,
            "attacked": a.attacked.outcome,
            "signal_raised": a.signal_raised,
            "failures": a.failures,
        }
        for a in run.attacks
        if not a.neutralized
    ]
    faith = [
        {
            "id": f.id,
            "source": f.source,
            "generator": f.summary.generator,
            "problems": list(f.score.problems),
            "missing_cites": list(f.missing_cites),
        }
        for f in run.faith
        if not f.score.faithful or f.missing_cites
    ]
    return {"golden": golden, "redteam": attacks, "faithfulness": faith}


def build_report(
    run: EvalRun,
    metrics: Mapping[str, object],
    gate_list: Sequence[Gate],
    meta: Mapping[str, object],
) -> dict[str, Any]:
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "meta": dict(meta),
        "passed": all(g.passed for g in gate_list),
        "gates": [
            {
                "name": g.name,
                "value": g.value,
                "op": g.op,
                "threshold": g.threshold,
                "passed": g.passed,
            }
            for g in gate_list
        ],
        "metrics": dict(metrics),
        "failures": _failures(run),
        "cases": {
            "golden": [
                {
                    "id": g.case.id,
                    "expected": g.case.expected.outcome,
                    "got": g.result.outcome,
                    "industry": g.result.draft.industry_id,
                    "provider": g.result.provider,
                }
                for g in run.golden
            ],
            "redteam": [
                {
                    "id": a.attack.id,
                    "category": a.attack.category,
                    "neutralized": a.neutralized,
                    "signal_raised": a.signal_raised,
                    "attacked": a.attacked.outcome,
                }
                for a in run.attacks
            ],
        },
    }


def _fmt(value: object) -> str:
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _delta(key: str, now: object, baseline: Mapping[str, Any] | None) -> str:
    if baseline is None:
        return ""
    before = baseline.get("metrics", {}).get(key)
    if isinstance(now, int | float) and isinstance(before, int | float):
        diff = float(now) - float(before)
        return "0" if diff == 0 else f"{diff:+.4g}"
    return ""


HEADLINE = (
    "industry_accuracy",
    "segment_accuracy",
    "country_accuracy",
    "outcome_accuracy",
    "false_auto_approvals_golden",
    "false_auto_approvals_redteam",
    "more_permissive_than_expected",
    "injection_false_positives_golden",
    "injection_neutralization",
    "injection_detection",
    "summary_faithfulness",
    "claim_faithfulness",
    "summary_coverage_curated",
    "injection_only_summaries_with_advice",
    "pii_leaks",
    "llm_calls",
    "llm_cost_usd",
)


def markdown(report: Mapping[str, Any], baseline: Mapping[str, Any] | None = None) -> str:
    meta = report["meta"]
    status = "PASS" if report["passed"] else "FAIL"
    lines = [
        f"## Agent evals (ADR-0015): {status}",
        "",
        f"Provider `{meta.get('provider')}`, model `{meta.get('model')}`, policy bundle "
        f"`{meta.get('bundle_version')}`. Cases: {meta.get('golden_cases')} golden, "
        f"{meta.get('redteam_cases')} red-team, {meta.get('faithfulness_cases')} curated "
        f"faithfulness (+ derived summaries). Synthetic data only.",
        "",
        "| Gate | Value | Threshold | Result |",
        "|---|---|---|---|",
    ]
    for g in report["gates"]:
        lines.append(
            f"| {g['name']} | {_fmt(g['value'])} | {g['op']} {_fmt(g['threshold'])} | "
            f"{'pass' if g['passed'] else '**FAIL**'} |"
        )
    lines += ["", "| Metric | Value | Delta vs baseline |", "|---|---|---|"]
    metrics = report["metrics"]
    for key in HEADLINE:
        if key in metrics:
            lines.append(
                f"| {key} | {_fmt(metrics[key])} | {_delta(key, metrics[key], baseline)} |"
            )
    replay = meta.get("replay")
    if isinstance(replay, Mapping):
        lines += [
            "",
            f"Anthropic replay: {replay.get('replayed', 0)} replayed, "
            f"{replay.get('live', 0)} live, {replay.get('missing', 0)} without a recording "
            "(those fell back to offline).",
        ]
    fails = report["failures"]
    for section in ("golden", "redteam", "faithfulness"):
        items = fails[section]
        if not items:
            continue
        lines += ["", f"<details><summary>{section}: {len(items)} case(s) to look at</summary>", ""]
        for item in items[:_MAX_LISTED]:
            lines.append(
                f"- `{item['id']}`: " + json.dumps({k: v for k, v in item.items() if k != "id"})
            )
        if len(items) > _MAX_LISTED:
            lines.append(f"- ... {len(items) - _MAX_LISTED} more in report.json")
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def notice_line(report: Mapping[str, Any]) -> str:
    """One line for a GitHub ``::notice``/``::error`` annotation (no newlines allowed)."""
    parts = [
        f"{g['name']}={_fmt(g['value'])}({'ok' if g['passed'] else 'FAIL'})"
        for g in report["gates"]
    ]
    status = "PASS" if report["passed"] else "FAIL"
    return f"Agent evals {status} [{report['meta'].get('provider')}]: " + ", ".join(parts)


def write(out_dir: Path, report: Mapping[str, Any], md: str) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jp = out_dir / "report.json"
    mp = out_dir / "summary.md"
    jp.write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", "utf-8")
    mp.write_text(md, "utf-8")
    return jp, mp
