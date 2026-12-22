"""Run store against a real Postgres (migration 0046). Needs
``MINIONS_TEST_DATABASE_URL`` (a scratch database); skipped in CI."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from minions.runs.api import WorkFailure, run_scope

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")

MIGRATION = Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0046_run_records.sql"
T = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> object:
    import psycopg

    assert TEST_DB is not None
    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        # The columns 0046 adds live on tables older migrations create.
        conn.execute("CREATE TABLE IF NOT EXISTS cost_log (id bigserial PRIMARY KEY)")
        conn.execute("CREATE TABLE IF NOT EXISTS jobs (id uuid PRIMARY KEY)")
        conn.execute(MIGRATION.read_text())
        conn.execute(MIGRATION.read_text())  # idempotent
        conn.execute("TRUNCATE run_events, runs")
    from minions.runs.store_postgres import PostgresRunStore

    return PostgresRunStore()


def test_a_run_tree_round_trips(store: object) -> None:
    with run_scope("sprint_task", "task", tenant_id=T, project="p", store=store) as task:  # type: ignore[arg-type]
        with run_scope("pr", "PR #12", tenant_id=T, project="p", store=store) as pr:  # type: ignore[arg-type]
            pr.wait("review", "QA review on PR #12", ref="12")
        task.note("PR opened")
    got = store.get(T, pr.id)  # type: ignore[attr-defined]
    assert got.state == "waiting" and got.waiting_on.kind == "review"
    assert [r.id for r in store.children(T, task.id)] == [pr.id]  # type: ignore[attr-defined]
    assert [r.id for r in store.live(T, "p")] == [pr.id]  # type: ignore[attr-defined]
    assert store.live(OTHER) == []  # type: ignore[attr-defined]
    steps = [(e.step, e.status) for e in store.events(T, task.id)]  # type: ignore[attr-defined]
    assert ("run", "done") in steps


def test_a_typed_failure_round_trips(store: object) -> None:
    with pytest.raises(WorkFailure), run_scope("job", "j", tenant_id=T, store=store) as run:  # type: ignore[arg-type]
        raise WorkFailure("tests fail on the patch", step="preflight.test", evidence="2 failed")
    got = store.get(T, run.id)  # type: ignore[attr-defined]
    assert (
        got.state == "failed" and got.failure.kind == "work" and got.failure.evidence == "2 failed"
    )
