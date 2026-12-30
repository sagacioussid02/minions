"""#808 r1: the Postgres decision store's pending-only expiry, against a real
Postgres. Needs ``MINIONS_TEST_DATABASE_URL`` (a scratch database); skipped
otherwise. The table is the 0001 + 0005 decision shape plus tenant_id."""

from __future__ import annotations

import os
import threading
from uuid import uuid4

import pytest

from minions.models.decision import Decision, DecisionStatus, DecisionType

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
T = "11111111-1111-1111-1111-111111111111"

DDL = """
DROP TABLE IF EXISTS decisions;
CREATE TABLE decisions (
    id UUID PRIMARY KEY, project TEXT NOT NULL, status TEXT NOT NULL, type TEXT NOT NULL,
    risk TEXT, created_at TIMESTAMPTZ NOT NULL, resolved_at TIMESTAMPTZ,
    sprint_number INT, structured_plan JSONB, payload JSONB NOT NULL, tenant_id UUID
);
"""


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> object:
    import psycopg

    assert TEST_DB is not None
    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(DDL)
    from minions.approval.store_postgres import PostgresDecisionStore

    return PostgresDecisionStore()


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
