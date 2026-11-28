"""Policy bundles from ``PACKS_DIR`` + ``TENANTS_DIR/<tenant_id>`` (ADR-0002), cached by tenant
and hash.

``by_hash`` returns a bundle only if this process has loaded one with that hash. After a pack
change and a restart, an old pinned hash is unavailable and the decide step fails closed to T3 via
the engine's ``policy_version_mismatch``. A durable bundle registry (store the canonical document by
hash) is a follow-up; see docs/plan/coordination.md.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from onboardkit_policy import Bundle, load_bundle


class FileBundleSource:
    def __init__(self, packs_dir: Path, tenants_dir: Path, ttl_s: float = 60.0) -> None:
        self._packs = packs_dir
        self._tenants = tenants_dir
        self._ttl = ttl_s
        self._current: dict[str, tuple[float, Bundle]] = {}
        self._by_hash: dict[tuple[str, str], Bundle] = {}
        self._lock = threading.Lock()

    def _tenant_dir(self, tenant_id: str) -> Path | None:
        d = self._tenants / tenant_id
        return d if (d / "overlay.yaml").is_file() else None

    def current(self, tenant_id: str) -> Bundle:
        now = time.monotonic()
        with self._lock:
            hit = self._current.get(tenant_id)
            if hit and now - hit[0] < self._ttl:
                return hit[1]
        bundle = load_bundle(self._packs, self._tenant_dir(tenant_id))
        with self._lock:
            self._current[tenant_id] = (now, bundle)
            self._by_hash[(tenant_id, bundle.hash)] = bundle
        return bundle

    def by_hash(self, tenant_id: str, bundle_hash: str) -> Bundle | None:
        with self._lock:
            hit = self._by_hash.get((tenant_id, bundle_hash))
        if hit is not None:
            return hit
        cur = self.current(tenant_id)
        return cur if cur.hash == bundle_hash else None
