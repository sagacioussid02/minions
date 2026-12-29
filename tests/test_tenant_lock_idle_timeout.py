"""The tenant advisory lock outlives Neon's idle-in-transaction limit.

The execute and planning passes hold a transaction-scoped advisory lock by
keeping one transaction open, idle, while the crew works. With Neon's
5-minute idle_in_transaction_session_timeout the server ended that
transaction mid-pass, releasing the lock, and the job failed on exit.

The Postgres test needs ``MINIONS_TEST_DATABASE_URL`` (skipped otherwise).
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import pytest

from minions.scheduled import worker

TENANT = UUID("fc6c42ab-119b-4dd2-96f1-ad379983cb71")
TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")


class _Cur:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def execute(self, sql: str, params: Any = None) -> None:
        self.log.append(sql)

    def fetchone(self) -> tuple[bool]:
        return (True,)

    def __enter__(self) -> _Cur:
        return self

    def __exit__(self, *a: object) -> None:
        return None


class _Conn:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def cursor(self) -> _Cur:
        return _Cur(self.log)


def test_the_lock_transaction_lifts_the_idle_limit_before_locking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log: list[str] = []

    @contextmanager
    def fake_connect() -> Iterator[_Conn]:
        yield _Conn(log)

    monkeypatch.setattr("minions.db.connection.connect", fake_connect)
    with worker.tenant_execute_lock(TENANT) as acquired:
        assert acquired
    assert "idle_in_transaction_session_timeout" in log[0]
    assert "'2h', true" in log[0]  # bounded, and transaction-local
    assert "pg_try_advisory_xact_lock" in log[1]


@pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
def test_a_pass_longer_than_the_idle_limit_keeps_its_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    assert TEST_DB is not None
    sep = "&" if "?" in TEST_DB else "?"
    # The server's limit for these sessions is 1 second, as Neon's is 5 minutes.
    url = f"{TEST_DB}{sep}options=-c%20idle_in_transaction_session_timeout%3D1000"
    monkeypatch.setenv("MINIONS_DATABASE_URL", url)
    with worker.tenant_execute_lock(TENANT) as acquired:
        assert acquired
        time.sleep(2.5)  # the crew working
        # The lock is still held: a second session cannot take it.
        with psycopg.connect(TEST_DB) as other, other.cursor() as cur:
            cur.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{TENANT}:execute_approved",),
            )
            row = cur.fetchone()
            assert row is not None and row[0] is False
    # Leaving the block committed cleanly and released the lock.
    with psycopg.connect(TEST_DB) as other, other.cursor() as cur:
        cur.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"{TENANT}:execute_approved",),
        )
        row = cur.fetchone()
        assert row is not None and row[0] is True


@pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
def test_without_the_fix_the_server_would_end_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: the same idle wait on a plain transaction is ended by the server."""
    import psycopg

    assert TEST_DB is not None
    sep = "&" if "?" in TEST_DB else "?"
    url = f"{TEST_DB}{sep}options=-c%20idle_in_transaction_session_timeout%3D1000"
    with pytest.raises(psycopg.Error, match="idle-in-transaction"):  # noqa: PT012 - the wait
        with psycopg.connect(url) as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            time.sleep(2.5)
            cur.execute("SELECT 1")
