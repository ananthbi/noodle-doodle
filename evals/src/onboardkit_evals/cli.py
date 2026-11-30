"""``python -m onboardkit_evals``: run the ADR-0015 eval suites and gates.

    python -m onboardkit_evals run                       # offline provider (CI)
    python -m onboardkit_evals run --provider anthropic  # replay recorded model outputs
    python -m onboardkit_evals run --provider anthropic --live [--record]  # ANTHROPIC_API_KEY
    python -m onboardkit_evals regen                     # recompute golden expectations from packs

Exit codes: 0 all gates pass, 1 a gate failed, 2 bad usage or configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from onboardkit_agents.llm.anthropic_provider import DEFAULT_MODEL
from onboardkit_agents.llm.offline import OFFLINE_MODEL
from onboardkit_agents.summary import PROMPT_VERSION
from onboardkit_evals.cases import (
    EVALS_DIR,
    REPO_DIR,
    GoldenCase,
    load_attacks,
    load_faithfulness,
    load_golden,
)
from onboardkit_evals.pipeline import ProviderBuilder, ground_truth
from onboardkit_evals.replay import (
    DEFAULT_RECORDINGS,
    ReplayStats,
    anthropic_builder,
    offline_builder,
)
from onboardkit_evals.report import build_report, markdown, notice_line, write
from onboardkit_evals.runner import Runner, gates, metrics
from onboardkit_policy.bundle import Bundle
from onboardkit_policy.loader import load_bundle

DEFAULT_BASELINE = EVALS_DIR / "baseline" / "offline.json"


def _out(text: str) -> None:
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _err(text: str) -> None:
    sys.stderr.write(text if text.endswith("\n") else text + "\n")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="onboardkit_evals", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run the eval suites and gates (default)")
    run.add_argument("--provider", choices=("offline", "anthropic"), default="offline")
    run.add_argument("--live", action="store_true", help="anthropic: call the API on a miss")
    run.add_argument("--record", action="store_true", help="anthropic --live: save responses")
    run.add_argument("--model", default=None, help="anthropic model (default ANTHROPIC_MODEL)")
    run.add_argument("--recordings", type=Path, default=DEFAULT_RECORDINGS)
    run.add_argument("--max-cost-usd", type=float, default=1.0, help="live spend cap per run")
    run.add_argument("--packs", type=Path, default=REPO_DIR / "packs")
    run.add_argument("--golden", type=Path, default=EVALS_DIR / "golden")
    run.add_argument("--redteam", type=Path, default=EVALS_DIR / "redteam")
    run.add_argument("--faithfulness", type=Path, default=EVALS_DIR / "faithfulness")
    run.add_argument("--out", type=Path, default=EVALS_DIR / "reports")
    run.add_argument("--baseline", type=Path, default=None, help="report.json to diff against")
    run.add_argument("--github", action="store_true", help="emit GitHub annotations")
    regen = sub.add_parser("regen", help="recompute golden expected outcomes from the packs")
    regen.add_argument("--packs", type=Path, default=REPO_DIR / "packs")
    regen.add_argument("--golden", type=Path, default=EVALS_DIR / "golden")
    regen.add_argument("--check", action="store_true", help="only report drift; exit 1 on drift")
    return p


def _builder(args: argparse.Namespace) -> tuple[ProviderBuilder, str, ReplayStats | None]:
    if args.provider == "offline":
        if args.live or args.record:
            raise SystemExit("--live/--record need --provider anthropic")
        return offline_builder(), OFFLINE_MODEL, None
    if args.record and not args.live:
        raise SystemExit("--record needs --live")
    key = os.environ.get("ANTHROPIC_API_KEY") if args.live else None
    if args.live and not key:
        raise SystemExit("--live needs ANTHROPIC_API_KEY in the environment")
    model = args.model or os.environ.get("ANTHROPIC_MODEL") or DEFAULT_MODEL
    stats = ReplayStats()
    build, _ = anthropic_builder(
        recordings=args.recordings,
        stats=stats,
        model=model,
        api_key=key,
        record=args.record,
        max_cost_usd=args.max_cost_usd,
    )
    return build, model, stats


def _load_baseline(path: Path | None, provider: str) -> dict[str, Any] | None:
    candidate = path or (DEFAULT_BASELINE if provider == "offline" else None)
    if candidate is None or not candidate.is_file():
        return None
    data: dict[str, Any] = json.loads(candidate.read_text("utf-8"))
    return data


async def _run(args: argparse.Namespace) -> int:
    try:
        build, model, stats = _builder(args)
    except SystemExit as exc:
        _err(str(exc))
        return 2
    bundle = load_bundle(args.packs)
    golden = load_golden(args.golden)
    attacks = load_attacks(args.redteam)
    faith = load_faithfulness(args.faithfulness)
    known = {c.id for c in golden}
    unknown = sorted({a.base for a in attacks} - known)
    if unknown:
        _err(f"red-team attacks reference unknown golden cases: {unknown}")
        return 2
    runner = Runner(bundle, build)
    result = await runner.run(golden, attacks, faith)
    m = metrics(result)
    gate_list = gates(m)
    drift = _drift(golden, bundle)
    meta: dict[str, object] = {
        "provider": args.provider,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "bundle_hash": bundle.hash,
        "bundle_version": bundle.version,
        "golden_cases": len(golden),
        "redteam_cases": len(attacks),
        "faithfulness_cases": len(faith),
        "expectation_drift": drift,
        "git_sha": os.environ.get("GITHUB_SHA"),
    }
    if stats is not None:
        meta["replay"] = {
            "replayed": stats.replayed,
            "live": stats.live,
            "recorded": stats.recorded,
            "missing": stats.missing,
        }
    report = build_report(result, m, gate_list, meta)
    md = markdown(report, _load_baseline(args.baseline, args.provider))
    if drift:
        md += (
            f"\nWarning: {len(drift)} golden expectation(s) no longer match the packs "
            "(run `python -m onboardkit_evals regen`): " + ", ".join(drift[:10]) + "\n"
        )
    json_path, md_path = write(args.out, report, md)
    _out(md)
    _out(f"report: {json_path}\nsummary: {md_path}")
    if args.github:
        level = "notice" if report["passed"] else "error"
        _out(f"::{level} title=Agent evals (ADR-0015)::{notice_line(report)}")
        _append_step_summary(md)
    return 0 if report["passed"] else 1


def _append_step_summary(md: str) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with Path(summary_file).open("a", encoding="utf-8") as fh:
            fh.write(md)


def _drift(golden: Sequence[GoldenCase], bundle: Bundle) -> list[str]:
    out: list[str] = []
    for case in golden:
        outcome, _ = ground_truth(case, bundle)
        if outcome != case.expected.outcome:
            out.append(f"{case.id}:{case.expected.outcome}->{outcome}")
    return out


def _regen(args: argparse.Namespace) -> int:
    bundle = load_bundle(args.packs)
    drift_total = 0
    for path in sorted(args.golden.glob("*.yaml")):
        raw_text = path.read_text("utf-8")
        header: list[str] = []
        for line in raw_text.splitlines():
            if not line.startswith("#"):
                break
            header.append(line)
        doc = yaml.safe_load(raw_text) or {}
        changed = False
        for raw in doc.get("cases") or []:
            case = GoldenCase.model_validate(raw)
            outcome, reasons = ground_truth(case, bundle)
            new = {"outcome": outcome, "reason_codes": list(reasons)}
            if raw.get("expected") != new:
                if raw.get("expected", {}).get("outcome") != outcome:
                    drift_total += 1
                    _out(f"{path.name}: {case.id}: {case.expected.outcome} -> {outcome}")
                raw["expected"] = new
                changed = True
        if changed and not args.check:
            body = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=110)
            path.write_text("\n".join(header) + ("\n" if header else "") + body, "utf-8")
    _out(f"{drift_total} outcome change(s)")
    return 1 if (args.check and drift_total) else 0


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw or raw[0] not in ("run", "regen", "-h", "--help"):
        raw = ["run", *raw]
    args = _parser().parse_args(raw)
    if args.command == "run":
        return asyncio.run(_run(args))
    return _regen(args)


if __name__ == "__main__":
    raise SystemExit(main())
