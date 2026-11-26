"""Command line: validate packs, simulate proposals, run a scripted demo.

  python -m onboardkit.cli validate
  python -m onboardkit.cli simulate proposals/add_canada.yaml
  python -m onboardkit.cli demo
"""
from __future__ import annotations

import argparse
import json
import sys

import yaml

from .orchestrator import Orchestrator
from .packs import PackRegistry
from .simulator import compare


def cmd_validate(_):
    r = PackRegistry.load()
    print(f"OK  policy {r.version}: {len(r.regions)} regions, {len(r.industries)} industries, "
          f"{len(r.segments)} segments, {len(r.integrations)} integrations")


def cmd_simulate(args):
    proposal = yaml.safe_load(open(args.proposal))
    base = PackRegistry.load()
    result = compare(base, base.with_overrides(proposal["override"]), n=args.n)
    print(f"Proposal: {proposal.get('title')}\n")
    print(f"{'metric':<24}{'baseline':>14}{'proposal':>14}{'delta':>14}")
    for k, d in result["delta"].items():
        print(f"{k:<24}{result['baseline'][k]:>14,}{result['proposal'][k]:>14,}{d:>+14,}")
    print("\n" + result["summary"])
    if args.json:
        print(json.dumps(result, indent=2))


def cmd_demo(_):
    o = Orchestrator()
    script = [
        ("I make soy candles and sell on Instagram and at the farmers market. It's just me. "
         "instagram.com/mayaslowburn", ["yes", {"type": "provide_documents",
                                                "documents": {"identity": "D1234567", "tax_id": "123-45-6789"}},
                                        {"type": "simulate_payment"}]),
        ("Hempwell GmbH, team of 12, sells CBD oils from Berlin. hempwell.de", ["yes", "docs"]),
    ]
    for text, steps in script:
        case = o.start(text)
        print(f"\n=== {case.id}\nMERCHANT: {text}\nAGENT: {case.messages[-1].text}")
        for step in steps:
            if step == "docs":
                step = {"type": "provide_documents", "documents": {c: "DOC-123" for c in case.pending_documents()}}
            case = o.handle(case.id, message=step) if isinstance(step, str) else o.handle(case.id, action=step)
            print(f"MERCHANT: {step if isinstance(step, str) else step['type']}\nAGENT: {case.messages[-1].text}")
        if case.decision:
            print(f"-> {case.decision.tier.value}, risk {case.decision.risk_score}: {case.decision.reasons}")
    print("\naudit chain:", o.audit.verify())


def main(argv=None):
    ap = argparse.ArgumentParser(prog="onboardkit")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate").set_defaults(fn=cmd_validate)
    s = sub.add_parser("simulate")
    s.add_argument("proposal")
    s.add_argument("--n", type=int, default=5000)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_simulate)
    sub.add_parser("demo").set_defaults(fn=cmd_demo)
    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except ValueError as e:
        print(f"ERROR {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
