"""Minimal JSON API + static UI using only the standard library (no framework lock-in).

Run:  python -m onboardkit.server   (defaults to http://127.0.0.1:8000)
"""
from __future__ import annotations

import json
import os
import re
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from .metrics import funnel
from .models import Stage, utcnow
from .orchestrator import Orchestrator
from .simulator import compare

WEB = Path(__file__).resolve().parent.parent / "web"
PROPOSALS = Path(__file__).resolve().parent.parent / "proposals"
MAX_BODY = 256 * 1024


def build_app(orch: Orchestrator | None = None):
    orch = orch or Orchestrator(db_path=os.environ.get("ONBOARDKIT_DB", ":memory:"))
    reviewer_token = os.environ.get("ONBOARDKIT_REVIEWER_TOKEN")

    class Handler(BaseHTTPRequestHandler):
        server_version = "OnboardKit/0.1"

        def log_message(self, fmt, *args):  # keep demo output quiet
            pass

        # ---------------- helpers
        def _send(self, code: int, payload, ctype="application/json"):
            body = payload if isinstance(payload, bytes) else json.dumps(payload, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ValueError("request too large")
            return json.loads(self.rfile.read(length) or b"{}")

        def _reviewer_ok(self) -> bool:
            return not reviewer_token or self.headers.get("X-Reviewer-Token") == reviewer_token

        # ---------------- routes
        def do_GET(self):
            try:
                p = self.path.split("?")[0]
                if p in ("/", "/index.html"):
                    return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
                if m := re.fullmatch(r"/api/cases/([\w-]+)", p):
                    return self._send(200, orch._get(m.group(1)).model_dump(mode="json"))
                if p == "/api/review":
                    if not self._reviewer_ok():
                        return self._send(403, {"error": "reviewer token required"})
                    return self._send(200, [orch.evidence_pack(c.id) for c in orch.cases.all(Stage.IN_REVIEW.value)])
                if p == "/api/metrics":
                    return self._send(200, funnel(orch.cases.all()))
                if p == "/api/packs":
                    r = orch.registry
                    return self._send(200, {"version": r.version, "regions": sorted(r.regions),
                                            "industries": sorted(r.industries), "segments": sorted(r.segments),
                                            "thresholds": r.policy.thresholds})
                if p == "/api/proposals":
                    return self._send(200, {f.name: f.read_text() for f in sorted(PROPOSALS.glob("*.yaml"))})
                if p == "/api/audit/verify":
                    return self._send(200, orch.audit.verify())
                return self._send(404, {"error": "not found"})
            except KeyError:
                return self._send(404, {"error": "case not found"})

        def do_POST(self):
            try:
                p, data = self.path.split("?")[0], self._body()
                if p == "/api/cases":
                    text = str(data.get("text", "")).strip()
                    if not text:
                        return self._send(400, {"error": "text is required"})
                    return self._send(201, orch.start(text[:4000]).model_dump(mode="json"))
                if m := re.fullmatch(r"/api/cases/([\w-]+)/messages", p):
                    msg = data.get("text")
                    case = orch.handle(m.group(1), message=str(msg)[:4000] if msg else None,
                                       action=data.get("action"))
                    return self._send(200, case.model_dump(mode="json"))
                if m := re.fullmatch(r"/api/review/([\w-]+)", p):
                    if not self._reviewer_ok():
                        return self._send(403, {"error": "reviewer token required"})
                    case = orch.review(m.group(1), bool(data.get("approve")), str(data.get("analyst", "")),
                                       str(data.get("note", ""))[:1000])
                    return self._send(200, case.model_dump(mode="json"))
                if p == "/api/simulate":
                    proposal = yaml.safe_load(data.get("proposal") or "") or {}
                    candidate = orch.registry.with_overrides(proposal.get("override", {}))
                    return self._send(200, {"title": proposal.get("title"),
                                            **compare(orch.registry, candidate, n=int(data.get("n", 5000)))})
                if p == "/api/policy/apply":
                    proposal = yaml.safe_load(data.get("proposal") or "") or {}
                    approver = str(data.get("approver", "")).strip()
                    if not approver or approver == proposal.get("author"):
                        return self._send(400, {"error": "a second person (not the author) must approve"})
                    candidate = orch.registry.with_overrides(proposal.get("override", {}))
                    orch.set_registry(candidate, approver, proposal.get("title", ""))
                    return self._send(200, {"applied": True, "version": candidate.version})
                if p == "/api/activation/run":
                    hours = float(data.get("hours_ahead", 0))
                    return self._send(200, orch.run_activation(now=utcnow() + timedelta(hours=hours)))
                return self._send(404, {"error": "not found"})
            except KeyError:
                return self._send(404, {"error": "case not found"})
            except (ValueError, yaml.YAMLError) as e:
                return self._send(400, {"error": str(e)})

    return Handler, orch


def main():
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    handler, orch = build_app()
    print(f"OnboardKit running on http://{host}:{port}  (llm={orch.llm.name}, payments={orch.payments.name}, "
          f"policy={orch.registry.version})")
    ThreadingHTTPServer((host, port), handler).serve_forever()


if __name__ == "__main__":
    main()
