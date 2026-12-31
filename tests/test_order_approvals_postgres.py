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
from minions.orders.approval_store import (
    ApprovalConflictError,
    Revocation,
    StaleApprovalError,
    TenantScopeError,
)
from minions.orders.approval_store_postgres import PostgresApprovalStore
from tests.test_order_approvals import NOW, OTHER, T, plan, scope

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
MIGRATION = next(Path("src/minions/db/migrations").glob("*_order_plan_approvals.sql"))
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")
D = scope().decision_id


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


def rec(store, p, *, event=None, at=NOW, s=None):  # type: ignore[no-untyped-def]
    return store.record(s or scope(), p, war_room_id=None, approval_event_id=event or str(uuid4()),
                        approved_at=at, approved_by="owner")  # fmt: skip


def test_native_events_numbering_revoke_and_no_resurrection(pg) -> None:  # type: ignore[no-untyped-def]
    conn, store = pg
    e1 = str(uuid4())
    with tenant_scope(T):
        first, res = rec(store, plan(), event=e1, at=NOW + timedelta(minutes=10))
        assert res == "written" and first.sequence == 1
        again, res = rec(store, plan(), event=e1, at=NOW + timedelta(minutes=10))
        assert res == "duplicate" and again.epoch == first.epoch
        with pytest.raises(ApprovalConflictError):
            rec(store, plan(goal="other"), event=e1, at=NOW + timedelta(minutes=10))
        with pytest.raises(ApprovalConflictError, match="another scope"):
            rec(store, plan(), at=NOW + timedelta(minutes=11), s=scope(generation=2))
        r = Revocation(tenant_id=T, epoch=first.epoch, revoked_at=NOW + timedelta(minutes=20),
                       revoked_by="owner", reason="wrong")  # fmt: skip
        assert store.revoke(D, r) == "written" and store.revoke(D, r) == "duplicate"
        assert store.current(T, D) is None
        with pytest.raises(StaleApprovalError):
            rec(store, plan(), at=NOW)  # a delayed older event
        third, _ = rec(store, plan(), at=NOW + timedelta(minutes=30))
        assert third.supersedes == first.epoch and store.current(T, D) == third
    with tenant_scope(OTHER), pytest.raises(TenantScopeError):
        store.history(T, D)
    assert conn.execute("SELECT count(*) FROM order_plan_approvals").fetchone() == (2,)


def test_native_concurrent_approvals_form_one_verified_chain(pg) -> None:  # type: ignore[no-untyped-def]
    conn, store = pg
    plans = [plan(bugs=[PlanItem(title=f"bug {i}")]) for i in range(6)]

    def run(i: int):  # type: ignore[no-untyped-def]
        with tenant_scope(T):
            try:
                return rec(store, plans[i], at=NOW + timedelta(minutes=i))[0]
            except StaleApprovalError:
                return None  # arrived after a later approval: refused, never current

    with ThreadPoolExecutor(max_workers=6) as pool:
        out = [r for r in pool.map(run, range(6)) if r is not None]
    with tenant_scope(T):
        chain = store.history(T, D)
        assert store.current(T, D) == chain[-1]
    assert [r.sequence for r in chain] == list(range(1, len(chain) + 1)) and chain
    assert [r.approved_at for r in chain] == sorted(r.approved_at for r in chain)
    assert {r.epoch for r in out} == {r.epoch for r in chain}


def test_native_rls_append_only_and_schema_backstops(pg) -> None:  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.types.json import Jsonb

    conn, store = pg
    with tenant_scope(T):
        first, _ = rec(store, plan())
        second, _ = rec(store, plan(bugs=[]), at=NOW + timedelta(hours=1))
    cols = (
        "tenant_id, decision_id, sequence, epoch, approval_event_id, supersedes, project_id, "
        "generation, repo, source_revision, approved_revision, approved_at, approved_by, "
        "idempotency_key, record"
    )

    def insert(row: dict, column_only: dict | None = None, **over: object) -> None:  # type: ignore[type-arg]
        v = {
            "tenant_id": T, "decision_id": D, "sequence": 3, "epoch": str(uuid4()),
            "approval_event_id": str(uuid4()), "supersedes": second.epoch,
            "project_id": first.scope.project_id, "generation": 1, "repo": "acme/tally",
            "source_revision": first.source_revision,
            "approved_revision": first.approved_revision,
            "approved_at": NOW + timedelta(hours=2), "approved_by": "owner",
            "idempotency_key": "c" * 64,
        } | over  # fmt: skip
        record = row | {k: v[k] for k in ("epoch", "approval_event_id", "sequence",
                                          "supersedes", "approved_by", "idempotency_key")}  # fmt: skip
        record["approved_at"] = v["approved_at"].isoformat()  # type: ignore[attr-defined]
        v |= column_only or {}
        conn.execute(
            f"INSERT INTO order_plan_approvals ({cols}) VALUES "
            "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (*v.values(), Jsonb(record)),
        )

    row = first.model_dump(mode="json")
    with conn.transaction():
        conn.execute("SET LOCAL ROLE minions_app")
        assert conn.execute("SELECT count(*) FROM order_plan_approvals").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (T,))
        assert conn.execute("SELECT count(*) FROM order_plan_approvals").fetchone() == (2,)
        for sql in ("UPDATE order_plan_approvals SET approved_by = 'x'",
                    "DELETE FROM order_plan_approvals", "TRUNCATE order_plan_revocations"):  # fmt: skip
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(sql)
        # An orphan link (not the previous number's epoch) is refused.
        with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
            insert(row, supersedes=str(uuid4()))
        with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
            insert(row, supersedes=first.epoch)  # skips the previous number
        # Columns that disagree with the stored record are refused.
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            insert(row, {"approved_at": NOW + timedelta(hours=5)})
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            insert(row, {"approved_by": "someone else"})
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            insert(row, {"sequence": 4})
        # A revocation for another decision's approval, or another tenant, fails.
        with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
            conn.execute(
                "INSERT INTO order_plan_revocations VALUES (%s, %s, %s, now(), 'x', 'y')",
                (T, str(uuid4()), first.epoch),
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(
                "INSERT INTO order_plan_revocations VALUES (%s, %s, %s, now(), 'x', 'y')",
                (OTHER, D, first.epoch),
            )
