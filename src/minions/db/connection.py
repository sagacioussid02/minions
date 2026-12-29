"""Postgres (Neon) connection helper.

Resolves the connection string from the secrets backend chain — env var
``MINIONS_DATABASE_URL`` wins, then the standard ``DATABASE_URL`` env var,
then the secrets resolver under name ``database-url``. Raises
``SecretNotFound`` if none resolve, so callers can fall back to JSON.
"""

from __future__ import annotations

import contextvars
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg import Connection

from minions.secrets import SecretNotFound, get_secret

# The tenant whose rows this process's writes should attribute to. ``None``
# (the default) means "founder" — every existing table's ``tenant_id`` column
# DEFAULT already falls back to the founder tenant when this GUC is unset, so
# founder-only code paths need no changes. Tenant-scoped cron/CLI entrypoints
# enter a scope once per manifest via ``tenant_scope()``.
_active_tenant: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "minions_active_tenant", default=None
)


# The NOBYPASSRLS role a tenant-scoped connection switches into. The login
# role (Neon's ``neondb_owner``) has BYPASSRLS, so without this switch the
# RLS policies never apply and a "tenant-scoped" read sees every tenant's
# rows: a tenant's scrum loaded founder decisions and questions and died on
# their legacy values (#224). Matches the org repo's 0015_tenant_rls design.
# Override with MINIONS_DB_APP_ROLE; set it to "" only for local databases
# without the role.
_APP_ROLE_ENV = "MINIONS_DB_APP_ROLE"
_DEFAULT_APP_ROLE = "minions_app"
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _app_role() -> str | None:
    role = os.environ.get(_APP_ROLE_ENV, _DEFAULT_APP_ROLE)
    if role == "":
        return None
    if not _IDENT_RE.match(role):
        raise ValueError(f"unsafe {_APP_ROLE_ENV}: {role!r}")
    return role


@contextmanager
def tenant_scope(tenant_id: str) -> Iterator[None]:
    """Scope every ``connect()`` opened in this context to ``tenant_id``.

    Each connection opened while active switches into the NOBYPASSRLS app
    role and sets the ``app.tenant_id`` GUC, both transaction-local (``SET
    LOCAL``), so they never leak across pooled connections. RLS then limits
    every read and write to that tenant, and an INSERT that omits
    ``tenant_id`` picks it up from the column DEFAULT. Nestable; restores the
    previous scope on exit.
    """
    token = _active_tenant.set(str(tenant_id))
    try:
        yield
    finally:
        _active_tenant.reset(token)


def active_tenant() -> str | None:
    """The tenant ``tenant_scope`` is scoping connections to, or None (founder)."""
    return _active_tenant.get()


@contextmanager
def unscoped() -> Iterator[None]:
    """Run ``connect()`` as the login role, outside any tenant scope.

    Only for work that touches no tenant data, such as a store creating its
    own table on first use. ``minions_app`` may not run DDL, so that setup
    must not run inside a tenant scope (#224). Restores the previous scope on
    exit.
    """
    token = _active_tenant.set(None)
    try:
        yield
    finally:
        _active_tenant.reset(token)


def get_database_url() -> str:
    """Return the Postgres URL or raise ``SecretNotFound``.

    Order: ``MINIONS_DATABASE_URL`` env → ``DATABASE_URL`` env → secrets
    backend ``database-url``.
    """
    direct = os.environ.get("MINIONS_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if direct:
        return direct
    return get_secret("database-url")


def has_database_url() -> bool:
    """True iff a Postgres URL resolves cleanly. Never raises."""
    try:
        get_database_url()
        return True
    except SecretNotFound:
        return False


@contextmanager
def connect(*, snapshot: bool = False) -> Iterator[Connection]:
    """Open a Postgres connection using the resolved URL.

    Yields a ``psycopg.Connection`` with autocommit OFF so callers can
    wrap multi-statement work in transactions. Caller's ``with`` block
    commits on success / rolls back on exception via psycopg's protocol.

    ``snapshot=True`` (opt-in, for read-only reports) opens the first
    transaction as REPEATABLE READ READ ONLY. It is set on the connection
    before any statement runs, so the tenant scope's role switch and GUC
    below run inside that one snapshot: Postgres refuses ``SET TRANSACTION
    ISOLATION`` once a query has run in the transaction.
    """
    import psycopg

    url = get_database_url()
    # TCP keepalives: crew jobs sit in long LLM calls between DB writes, and
    # Neon's pooled endpoint reaps connections that idle through them — the
    # next write then dies with "Connection unexpectedly closed" (tenant
    # planning runs, 2026-12-04). Keepalives keep the socket warm so the
    # pooler/NAT does not reap it mid-run.
    with psycopg.connect(
        url, keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=5
    ) as conn:
        if snapshot:
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            conn.read_only = True
        tenant_id = _active_tenant.get()
        if tenant_id is not None:
            role = _app_role()
            with conn.cursor() as cur:
                if role is not None:
                    # SET ROLE takes no bound parameter; the name is checked as a
                    # bare identifier above. LOCAL: it ends with the transaction,
                    # like the GUC below, so a pooled connection never keeps it.
                    cur.execute(f'SET LOCAL ROLE "{role}"')
                # NOTE: SET LOCAL cannot take bound parameters in Postgres
                # (the server rejects the $1 placeholder), so use the
                # set_config() function form with is_local = true instead —
                # identical transaction-local semantics, parameter-safe.
                cur.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        yield conn
