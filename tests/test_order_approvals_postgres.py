"""Native PostgreSQL integration for the dark T-2 approved plan store.

No production database is resolved: supply MINIONS_TEST_DATABASE_URL
explicitly for a disposable scratch server with rights to create a temporary
schema and role.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from minions.db.connection import tenant_scope
from minions.models.sprint_plan import PlanItem
from minions.orders.approval_store import Revocation, TenantScopeError
from minions.orders.approval_store_postgres import PostgresApprovalStore
from minions.orders.materialize import approved_source
from tests.test_order_approvals import NOW, OTHER, T, frozen, plan, scope

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
MIGRATION = next(Path("src/minions/db/migrations").glob("*_order_plan_approvals.sql"))
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")


@pytest.fixture
def pg(monkeypatch):  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.conninfo import make_conninfo

    schema = "approvals_" + uuid4().hex
    assert PG
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
            conn.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO minions_app"
            )
            conn.execute(MIGRATION.read_text())
            conn.execute(MIGRATION.read_text())  # idempotent
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(PG, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            yield conn, PostgresApprovalStore()
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def rec(store, p, at=NOW, by="owner"):  # type: ignore[no-untyped-def]
    data, _ = approved_source(p)
    return store.record(scope(), frozen(p), data, approved_at=at, approved_by=by)


def test_native_record_numbering_revoke_and_no_resurrection(pg) -> None:  # type: ignore[no-untyped-def]
    conn, store = pg
    with tenant_scope(T):
        first, res = rec(store, plan())
        assert res == "written" and first.sequence == 1
        again, res = rec(store, plan())
        assert res == "duplicate" and again.epoch == first.epoch
        second, _ = rec(store, plan(bugs=[]), NOW + timedelta(hours=1))
        assert second.supersedes == first.epoch
        assert store.current(T, scope().decision_id) == second
        r = Revocation(tenant_id=T, epoch=second.epoch, revoked_at=NOW + timedelta(hours=2),
                       revoked_by="owner", reason="wrong")  # fmt: skip
        assert store.revoke(r) == "written" and store.revoke(r) == "duplicate"
        assert store.current(T, scope().decision_id) is None
        third, _ = rec(store, plan(), NOW + timedelta(hours=3))
        assert third.epoch != first.epoch and store.current(T, scope().decision_id) == third
        with pytest.raises(ValueError, match="no such approval"):
            store.revoke(r.model_copy(update={"epoch": str(uuid4())}))
    with tenant_scope(OTHER), pytest.raises(TenantScopeError):
        store.history(T, scope().decision_id)
    assert conn.execute("SELECT count(*) FROM order_plan_approvals").fetchone() == (3,)


def test_native_concurrent_approvals_never_share_a_number(pg) -> None:  # type: ignore[no-untyped-def]
    conn, store = pg
    plans = [plan(bugs=[PlanItem(title=f"bug {i}")]) for i in range(6)]

    def run(i: int):  # type: ignore[no-untyped-def]
        with tenant_scope(T):
            return rec(store, plans[i], NOW + timedelta(minutes=i))[0]

    with ThreadPoolExecutor(max_workers=6) as pool:
        out = list(pool.map(run, range(6)))
    assert sorted(r.sequence for r in out) == [1, 2, 3, 4, 5, 6]
    with tenant_scope(T):
        chain = store.history(T, scope().decision_id)
    assert [r.supersedes for r in chain[1:]] == [r.epoch for r in chain[:-1]]


def test_native_rls_append_only_and_schema_backstops(pg) -> None:  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.types.json import Jsonb

    conn, store = pg
    with tenant_scope(T):
        first, _ = rec(store, plan())
    with conn.transaction():
        conn.execute("SET LOCAL ROLE minions_app")
        assert conn.execute("SELECT count(*) FROM order_plan_approvals").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (T,))
        assert conn.execute("SELECT count(*) FROM order_plan_approvals").fetchone() == (1,)
        for sql in ("UPDATE order_plan_approvals SET approved_by = 'x'",
                    "DELETE FROM order_plan_approvals", "TRUNCATE order_plan_revocations"):  # fmt: skip
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(sql)
        # Another tenant's row is refused by RLS.
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(
                "INSERT INTO order_plan_revocations VALUES (%s, %s, now(), 'x', 'y')",
                (OTHER, first.epoch),
            )
    # Schema backstops: a record whose JSON disagrees with its columns, and a
    # second approval that supersedes nothing, are rejected by the database.
    row = first.model_dump(mode="json")
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute(
            "INSERT INTO order_plan_approvals VALUES (%s,%s,2,%s,NULL,%s,1,'acme/tally',%s,%s,"
            "now(),'owner',%s,%s)",
            (T, first.scope.decision_id, str(uuid4()), first.scope.project_id,
             first.source_revision, first.approved_revision, "b" * 64, Jsonb(row)),
        )  # fmt: skip
