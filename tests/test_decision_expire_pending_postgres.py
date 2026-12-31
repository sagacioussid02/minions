"""#808 r1: the Postgres decision store's pending-only expiry, against a real
Postgres. Needs ``MINIONS_TEST_DATABASE_URL`` (a scratch database); skipped
otherwise. The table is the 0001 + 0005 decision shape plus tenant_id."""

from __future__ import annotations

import os
import threading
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

# #808 r2 (Dot): production's decisions shape, read from its catalog: the
# tenant column defaults to the scope, and forced row-level security on it.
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
    """A scratch schema of its own (never another suite's decisions table),
    used through the tenant app role inside a tenant scope, as HQ and the
    crons use it."""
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


def _pending() -> Decision:
    return Decision(
        id=uuid4(),
        project="ts-tally",
        type=DecisionType.FEATURE,
        summary="Sprint 3 proposal for ts-tally",
        rationale="r",
        diff_or_plan="plan",
        proposer_role="manager",
        proposer_agent_id="manager@ts-tally",
        proposer_display_name="m",
        sprint_number=3,
        tenant_id=T,
    )


def test_a_pending_decision_is_expired_with_its_marks(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _pending()
    s.save(d)  # type: ignore[attr-defined]
    closed = s.expire_pending(
        d.id, "withdrawn by the system: superseded", {"superseded_marker": "pre-knowledge/k3-v1"}
    )  # type: ignore[attr-defined]
    assert closed is not None and closed.status is DecisionStatus.TIMED_OUT
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.TIMED_OUT
    assert got.resolved_reason == "withdrawn by the system: superseded"
    assert (got.__pydantic_extra__ or {})["superseded_marker"] == "pre-knowledge/k3-v1"
    # A second expiry finds nothing pending and changes nothing.
    assert s.expire_pending(d.id, "again") is None  # type: ignore[attr-defined]
    assert s.get(d.id).resolved_reason == "withdrawn by the system: superseded"  # type: ignore[attr-defined]


def test_an_owner_decision_always_wins(store: object) -> None:
    s = store  # type: ignore[assignment]
    for status in (DecisionStatus.APPROVED, DecisionStatus.REJECTED):
        d = _pending()
        s.save(d)  # type: ignore[attr-defined]
        s.update_status(d.id, status, reason="owner")  # type: ignore[attr-defined]
        assert s.expire_pending(d.id, "withdrawn") is None  # type: ignore[attr-defined]
        got = s.get(d.id)  # type: ignore[attr-defined]
        assert got.status is status and got.resolved_reason == "owner"


def test_racing_expiries_close_it_once(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _pending()
    s.save(d)  # type: ignore[attr-defined]
    results: list[object] = []
    barrier = threading.Barrier(4)

    def go(n: int) -> None:
        barrier.wait()
        results.append(s.expire_pending(d.id, f"withdrawn {n}"))  # type: ignore[attr-defined]

    threads = [threading.Thread(target=go, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r is not None for r in results) == 1


def test_808_r2_mark_pending_writes_marks_only_while_pending(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _pending()
    s.save(d)  # type: ignore[attr-defined]
    got = s.mark_pending(d.id, {"age_nudged_at": "2026-12-30T00:00:00+00:00"})  # type: ignore[attr-defined]
    assert got is not None and got.status is DecisionStatus.PENDING
    assert (got.__pydantic_extra__ or {})["age_nudged_at"].startswith("2026-12-30")
    assert s.get(d.id).summary == d.summary  # type: ignore[attr-defined]
    assert s.expire_pending(d.id, "superseded", {"superseded_marker": "m"})  # type: ignore[attr-defined]
    # A stamp after the withdrawal changes nothing and never brings it back.
    assert s.mark_pending(d.id, {"age_nudged_at": "later"}) is None  # type: ignore[attr-defined]
    after = s.get(d.id)  # type: ignore[attr-defined]
    assert after.status is DecisionStatus.TIMED_OUT
    assert (after.__pydantic_extra__ or {})["superseded_marker"] == "m"
    assert (after.__pydantic_extra__ or {})["age_nudged_at"].startswith("2026-12-30")


def test_808_r2_another_tenant_can_neither_expire_nor_stamp_it(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _pending()
    s.save(d)  # type: ignore[attr-defined]
    with tenant_scope(OTHER_T):
        assert s.get(d.id) is None  # type: ignore[attr-defined]
        assert s.expire_pending(d.id, "x") is None  # type: ignore[attr-defined]
        assert s.mark_pending(d.id, {"age_nudged_at": "x"}) is None  # type: ignore[attr-defined]
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.PENDING and "age_nudged_at" not in (
        got.__pydantic_extra__ or {}
    )


def _planned() -> Decision:
    from tests.test_already_on_main_strict import _feature, _plan

    d = _pending()
    d.structured_plan = _plan(_feature())
    return d


def test_807_expect_plan_expires_only_the_plan_that_was_checked(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _planned()
    s.save(d)  # type: ignore[attr-defined]
    read = s.get(d.id)  # type: ignore[attr-defined]
    assert read.structured_plan is not None
    checked = read.structured_plan.model_dump(mode="json")
    # A plan that differs from the stored one changes nothing.
    other = {**checked, "goal": "another plan"}
    assert s.expire_pending(d.id, "dup", {"m": 1}, expect_plan=other) is None  # type: ignore[attr-defined]
    assert s.get(d.id).status is DecisionStatus.PENDING  # type: ignore[attr-defined]
    # The plan as read back from the store round-trips and expires it.
    closed = s.expire_pending(d.id, "dup", {"m": 1}, expect_plan=checked)  # type: ignore[attr-defined]
    assert closed is not None and closed.status is DecisionStatus.TIMED_OUT
    assert (s.get(d.id).__pydantic_extra__ or {})["m"] == 1  # type: ignore[attr-defined]


def test_807_expect_plan_never_overrides_an_owner_decision(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _planned()
    s.save(d)  # type: ignore[attr-defined]
    checked = s.get(d.id).structured_plan.model_dump(mode="json")  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.APPROVED, reason="owner")  # type: ignore[attr-defined]
    assert s.expire_pending(d.id, "dup", expect_plan=checked) is None  # type: ignore[attr-defined]
    assert s.get(d.id).status is DecisionStatus.APPROVED  # type: ignore[attr-defined]


def test_807_racing_expect_plan_expiries_close_it_once(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _planned()
    s.save(d)  # type: ignore[attr-defined]
    checked = s.get(d.id).structured_plan.model_dump(mode="json")  # type: ignore[attr-defined]
    results: list[object] = []
    barrier = threading.Barrier(4)

    def go(n: int) -> None:
        barrier.wait()
        results.append(s.expire_pending(d.id, f"dup {n}", expect_plan=checked))  # type: ignore[attr-defined]

    threads = [threading.Thread(target=go, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r is not None for r in results) == 1


def test_807_r2_a_claim_closes_one_decision_per_key_across_rows(store: object) -> None:
    s = store  # type: ignore[assignment]
    ds = [_planned() for _ in range(4)]
    for d in ds:
        s.save(d)  # type: ignore[attr-defined]
    plans = {d.id: s.get(d.id).structured_plan.model_dump(mode="json") for d in ds}  # type: ignore[attr-defined]
    key = f"{T}:p1:{'a' * 40}"
    results: list[object] = []
    barrier = threading.Barrier(len(ds))

    def go(d: Decision) -> None:
        barrier.wait()
        results.append(
            s.expire_pending(  # type: ignore[attr-defined]
                d.id, "dup", {"duplicate_key": key}, expect_plan=plans[d.id], claim=key
            )
        )

    threads = [threading.Thread(target=go, args=(d,)) for d in ds]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r is not None for r in results) == 1
    pending = [d for d in ds if s.get(d.id).status is DecisionStatus.PENDING]  # type: ignore[attr-defined]
    assert len(pending) == 3
    # Another key (another project or commit) is not blocked by this one.
    other = pending[0]
    assert s.expire_pending(  # type: ignore[attr-defined]
        other.id, "dup", {"duplicate_key": "k2"}, expect_plan=plans[other.id], claim="k2"
    )


def test_807_r3_expect_scope_refuses_another_tenant_or_project(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _planned()
    s.save(d)  # type: ignore[attr-defined]
    plan = s.get(d.id).structured_plan.model_dump(mode="json")  # type: ignore[attr-defined]
    for scope in ((T, "other-project"), (OTHER_T, "ts-tally")):
        assert s.expire_pending(d.id, "dup", expect_plan=plan, expect_scope=scope) is None  # type: ignore[attr-defined]
    assert s.get(d.id).status is DecisionStatus.PENDING  # type: ignore[attr-defined]
    assert s.expire_pending(d.id, "dup", expect_plan=plan, expect_scope=(T, "ts-tally"))  # type: ignore[attr-defined]
