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

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._calls.append((sql, params))


class _FakeConn:
    def __init__(self, calls: list[tuple[str, tuple]]) -> None:
        self._calls = calls

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._calls)


@pytest.fixture()
def fake_psycopg(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple]]:
    calls: list[tuple[str, tuple]] = []
    module = types.ModuleType("psycopg")
    module.connect = lambda url: _FakeConn(calls)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", module)
    monkeypatch.setattr(
        db_connection, "get_database_url", lambda: "postgresql://unused/test"
    )
    return calls


def test_connect_sets_tenant_via_set_config(fake_psycopg: list) -> None:
    with db_connection.tenant_scope("tenant-123"):
        with db_connection.connect() as conn:
            assert isinstance(conn, _FakeConn)

    assert fake_psycopg, "expected one statement setting the tenant"
    sql, params = fake_psycopg[0]
    assert "set_config('app.tenant_id'" in sql
    assert params == ("tenant-123",)
    # The regression: a parameterized SET LOCAL must never come back.
    assert not sql.lstrip().upper().startswith("SET")


def test_connect_without_tenant_scope_issues_no_statement(
    fake_psycopg: list,
) -> None:
    with db_connection.connect():
        pass
    assert fake_psycopg == []
