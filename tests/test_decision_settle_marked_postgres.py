"""#534 r8: the Postgres decision store's marked-recovery finish, against a
real Postgres. Needs ``MINIONS_TEST_DATABASE_URL`` (a scratch database);
skipped otherwise. The table is the production decisions shape (see
test_decision_expire_pending_postgres.py, #808 r2)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest

from minions.db.connection import tenant_scope
from minions.models.decision import Decision, DecisionStatus, DecisionType

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
T = "11111111-1111-1111-1111-111111111111"
OTHER_T = "22222222-2222-2222-2222-222222222222"
FOUNDER = "22042ccc-806e-4a95-97d8-cc3339d23023"
MARK_KEY = "dossier_merge_reconcile"
MARK = {
    "effect": "merged",
    "pr_number": 7,
    "pr_url": "https://github.test/pr/7",
    "origin_status": "approved",
    "target_status": "executed",
    "reason": "merged",
}

DDL = f"""
CREATE TABLE decisions (
    id UUID PRIMARY KEY, project TEXT NOT NULL, status TEXT NOT NULL, type TEXT NOT NULL,
    risk TEXT, created_at TIMESTAMPTZ NOT NULL, resolved_at TIMESTAMPTZ,
    sprint_number INT, structured_plan JSONB, payload JSONB NOT NULL,
    tenant_id UUID DEFAULT COALESCE(
        NULLIF(current_setting('app.tenant_id', true), '')::uuid, '{FOUNDER}'::uuid),
    writer_db TEXT, writer_fleet TEXT, writer_commit TEXT
);
ALTER TABLE decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE decisions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON decisions
    USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
                                tenant_id))
    WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
                                     tenant_id));
"""


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    """A scratch schema of its own, used through the tenant app role
    inside a tenant scope, as HQ and the crons use it."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    assert TEST_DB is not None
    schema = "decisions_" + uuid4().hex
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(DDL)
            conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
            conn.execute("GRANT SELECT, INSERT, UPDATE ON decisions TO minions_app")
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(TEST_DB, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            from minions.approval.store_postgres import PostgresDecisionStore

            with tenant_scope(T):
                yield PostgresDecisionStore()
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def _marked() -> Decision:
    d = Decision(
        id=uuid4(),
        project="demo",
        type=DecisionType.DOSSIER_MERGE,
        summary="Merge the dossier PR",
        rationale="r",
        diff_or_plan="plan",
        proposer_role="manager",
        proposer_agent_id="manager@demo",
        proposer_display_name="m",
        tenant_id=T,
    )
    d.__pydantic_extra__ = {MARK_KEY: dict(MARK)}
    return d


def test_settle_marked_settles_at_the_origin_and_clears_the_mark(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _marked()
    s.save(d)  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.APPROVED, reason="approved")  # type: ignore[attr-defined]
    done = s.settle_marked(  # type: ignore[attr-defined]
        d.id,
        mark_key=MARK_KEY,
        expect_mark=MARK,
        expect_tenant=T,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.EXECUTED and got.resolved_reason == "merged"
    assert (got.model_extra or {}).get(MARK_KEY) is None


def test_settle_marked_preserves_a_terminal_owner_answer(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _marked()
    s.save(d)  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.REJECTED, reason="owner declined")  # type: ignore[attr-defined]
    done = s.settle_marked(  # type: ignore[attr-defined]
        d.id,
        mark_key=MARK_KEY,
        expect_mark=MARK,
        origin_status=DecisionStatus.PENDING,
        target_status=DecisionStatus.TIMED_OUT,
        reason="the dossier PR was merged by hand",
    )
    assert done is not None and done.status is DecisionStatus.REJECTED
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.REJECTED and got.resolved_reason == "owner declined"
    assert (got.model_extra or {}).get(MARK_KEY) is None


def test_settle_marked_refuses_a_marker_it_does_not_own(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _marked()
    s.save(d)  # type: ignore[attr-defined]
    assert (
        s.settle_marked(  # type: ignore[attr-defined]
            d.id,
            mark_key=MARK_KEY,
            expect_mark={**MARK, "pr_number": 8},
            origin_status=DecisionStatus.PENDING,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.PENDING
    assert (got.model_extra or {}).get(MARK_KEY) == MARK


def test_settle_marked_is_invisible_to_another_tenant(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _marked()
    s.save(d)  # type: ignore[attr-defined]
    with tenant_scope(OTHER_T):
        assert (
            s.settle_marked(  # type: ignore[attr-defined]
                d.id,
                mark_key=MARK_KEY,
                expect_mark=MARK,
                origin_status=DecisionStatus.PENDING,
                target_status=DecisionStatus.EXECUTED,
                reason="merged",
            )
            is None
        )
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.PENDING
    assert (got.model_extra or {}).get(MARK_KEY) == MARK


def test_settle_marked_binds_the_pr_url_exactly_on_postgres(store: object) -> None:
    """#534 r12: the Postgres settle_marked binds the record's PR
    URL as a field, exactly as the file store — a mismatch refuses
    the whole write (marker and status untouched) in the same
    FOR UPDATE step; the exact URL finishes the recovery."""
    s = store  # type: ignore[assignment]
    d = _marked()
    d.pr_url = "https://github.test/pr/7"
    s.save(d)  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.APPROVED, reason="approved")  # type: ignore[attr-defined]
    assert (
        s.settle_marked(  # type: ignore[attr-defined]
            d.id,
            mark_key=MARK_KEY,
            expect_mark=MARK,
            expect_tenant=T,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
            expect_pr_url=None,
        )
        is None
    )
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.APPROVED
    assert (got.model_extra or {}).get(MARK_KEY) == MARK
    done = s.settle_marked(  # type: ignore[attr-defined]
        d.id,
        mark_key=MARK_KEY,
        expect_mark=MARK,
        expect_tenant=T,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
        expect_pr_url="https://github.test/pr/7",
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert (got.model_extra or {}).get(MARK_KEY) is None
