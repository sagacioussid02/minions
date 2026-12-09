"""Regression tests for tenant scoping in ``minions.db.connection.connect``.

Bug (found live 2026-12-03, tenant_bootstrap workflow): connect() issued
``SET LOCAL app.tenant_id = %s`` with a bound parameter. Postgres SET
commands do not accept parameter placeholders, so the server rejected the
statement with ``syntax error at or near "$1"`` and every tenant-scoped
connection died on entry. The fix uses the ``set_config()`` function form,
which is parameter-safe with identical transaction-local semantics.
"""

from __future__ import annotations

import sys
import types

import pytest

from minions.db import connection as db_connection


class _FakeCursor:
    def __init__(self, calls: list[tuple[str, tuple]]) -> None:
        self._calls = calls

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._calls.append((sql, params))


class _FakeConn:
    def __init__(self, calls: list[tuple[str, tuple]]) -> None:
        self._calls = calls

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._calls)


@pytest.fixture
def fake_psycopg(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple]]:
    calls: list[tuple[str, tuple]] = []
    module = types.ModuleType("psycopg")

    def _fake_connect(url: str, **kwargs: object) -> _FakeConn:
        calls.append(("__connect__", (url, kwargs)))  # type: ignore[arg-type]
        return _FakeConn(calls)

    module.connect = _fake_connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", module)
    monkeypatch.setattr(db_connection, "get_database_url", lambda: "postgresql://unused/test")
    return calls


def test_connect_sets_tenant_via_set_config(fake_psycopg: list) -> None:
    with db_connection.tenant_scope("tenant-123"):
        with db_connection.connect() as conn:
            assert isinstance(conn, _FakeConn)

    statements = [(sql, params) for sql, params in fake_psycopg if sql != "__connect__"]
    guc = [(sql, params) for sql, params in statements if "set_config('app.tenant_id'" in sql]
    assert guc == [("SELECT set_config('app.tenant_id', %s, true)", ("tenant-123",))]
    # The regression: a *parameterized* SET LOCAL must never come back (the
    # server rejects the placeholder). SET LOCAL ROLE takes no parameter.
    for sql, params in statements:
        if sql.lstrip().upper().startswith("SET"):
            assert params == ()


def test_a_scoped_connection_drops_into_the_rls_role_first(fake_psycopg: list) -> None:
    """#224: the login role bypasses RLS, so a tenant scope must switch roles,
    or "tenant-scoped" reads see every tenant's rows."""
    with db_connection.tenant_scope("tenant-123"), db_connection.connect():
        pass
    statements = [sql for sql, _ in fake_psycopg if sql != "__connect__"]
    assert statements[0] == 'SET LOCAL ROLE "minions_app"'
    assert "set_config('app.tenant_id'" in statements[1]


def test_the_rls_role_can_be_overridden_or_disabled(
    fake_psycopg: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINIONS_DB_APP_ROLE", "tenant_reader")
    with db_connection.tenant_scope("t"), db_connection.connect():
        pass
    monkeypatch.setenv("MINIONS_DB_APP_ROLE", "")
    with db_connection.tenant_scope("t"), db_connection.connect():
        pass
    roles = [sql for sql, _ in fake_psycopg if sql.startswith("SET LOCAL ROLE")]
    assert roles == ['SET LOCAL ROLE "tenant_reader"']


def test_an_unsafe_role_name_is_refused(
    fake_psycopg: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINIONS_DB_APP_ROLE", 'x"; DROP TABLE decisions; --')
    with (
        pytest.raises(ValueError, match="unsafe MINIONS_DB_APP_ROLE"),
        db_connection.tenant_scope("t"),
        db_connection.connect(),
    ):
        pass


def test_connect_without_tenant_scope_issues_no_statement(
    fake_psycopg: list,
) -> None:
    with db_connection.connect():
        pass
    statements = [(sql, params) for sql, params in fake_psycopg if sql != "__connect__"]
    assert statements == []


def test_connect_enables_tcp_keepalives(fake_psycopg: list) -> None:
    """Crew connections must request TCP keepalives.

    Crew jobs idle in long LLM calls between DB writes; Neon's pooled
    endpoint reaps idle sockets, and the next write dies with
    "Connection unexpectedly closed" (tenant planning, 2026-12-04).
    """
    with db_connection.connect():
        pass
    connect_calls = [params for sql, params in fake_psycopg if sql == "__connect__"]
    assert len(connect_calls) == 1
    _url, kwargs = connect_calls[0]
    assert kwargs["keepalives"] == 1
    assert kwargs["keepalives_idle"] == 30


def test_unscoped_runs_as_the_login_role_inside_a_tenant_scope(fake_psycopg: list) -> None:
    """Stores create their tables lazily; that DDL must run as the login role,
    because minions_app may not run DDL (#224)."""
    with db_connection.tenant_scope("t"):
        with db_connection.unscoped(), db_connection.connect():
            pass
        with db_connection.connect():
            pass
    statements = [sql for sql, _ in fake_psycopg if sql != "__connect__"]
    # Only the second (scoped) connection switches role.
    assert statements.count('SET LOCAL ROLE "minions_app"') == 1
    assert db_connection._active_tenant.get() is None


def test_lazy_table_setup_in_every_store_runs_unscoped() -> None:
    import inspect

    from minions.agile.store_postgres import PostgresAgileStore
    from minions.learning.store_postgres import PostgresAgentLearningStore
    from minions.spokesperson.store_postgres import PostgresInterviewStore

    for method in (
        PostgresAgileStore._ensure_tables,
        PostgresAgentLearningStore._ensure_table,
        PostgresInterviewStore._ensure_tables,
    ):
        assert "with unscoped(), connect()" in inspect.getsource(method), method.__qualname__
