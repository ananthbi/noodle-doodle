"""Request-scoped tenant context (ADR-0016).

The tenant id always comes from a verified token (or server-side host resolution for
anonymous sessions), never from a request body. `db.tenant_session` copies it into Postgres as
`app.tenant_id` per transaction.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from onboardkit_core.ids import is_valid_id

_current_tenant: ContextVar[str | None] = ContextVar("onboardkit_tenant_id", default=None)


class TenantContextError(RuntimeError):
    """Raised when tenant-scoped work runs without a (valid) tenant context: fail closed."""


def current_tenant_id() -> str:
    tenant_id = _current_tenant.get()
    if tenant_id is None:
        raise TenantContextError("no tenant context")
    return tenant_id


def current_tenant_id_or_none() -> str | None:
    return _current_tenant.get()


@contextmanager
def tenant_context(tenant_id: str) -> Iterator[str]:
    """Bind `tenant_id` for the duration of the block (async-safe via contextvars)."""
    if not is_valid_id("ten", tenant_id):
        raise TenantContextError("invalid tenant id")
    token = _current_tenant.set(tenant_id)
    try:
        yield tenant_id
    finally:
        _current_tenant.reset(token)
