"""In-process api with in-memory fakes (no Postgres/Redis/DBOS) for a quick local contract run.

    tests/contract/run.sh --memory

CI runs the same Schemathesis suite against the real compose api (`tests/contract/run.sh`), which
is the gate; this target only shortens the feedback loop on a laptop without Docker.
"""

from __future__ import annotations

from onboardkit_api.app import create_app
from onboardkit_api.testing import make_test_deps

app = create_app(make_test_deps())
