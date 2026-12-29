"""Sprint audit store (openspec sprint-audit task 2). The Postgres half needs
``MINIONS_TEST_DATABASE_URL`` (a scratch database) and is skipped in CI."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions.sprint_audit.rules import PlannedTask, PrFile, SprintPR, audit_sprint
from minions.sprint_audit.store import SprintAuditStore, SprintAuditStoreLike, StoredAudit
from minions.sprint_audit.store_factory import make_sprint_audit_store

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATION = Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0048_phase1.sql"
T = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def _audit(decision: str, *, tenant: str = T, at: datetime = NOW) -> StoredAudit:
    verdict = audit_sprint(
        [SprintPR(7, True, (PrFile("src/a.py", 30, 2, "@@\n+x"),), "t1")],
        [PlannedTask("t1", "feature", "done")],
    )
    return StoredAudit.of(
        verdict, tenant_id=tenant, project="demo", decision_id=decision, sprint_number=4,
        closed_by="all_tasks_ended", now=at,
    )  # fmt: skip


@pytest.fixture(params=["json", "postgres"])
def store(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SprintAuditStoreLike]:
    if request.param == "json":
        yield SprintAuditStore(tmp_path / "audits.json")
        return
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS jobs (kind TEXT)")  # scratch db only
        conn.execute(MIGRATION.read_text())
        conn.execute(MIGRATION.read_text())  # idempotent
        conn.execute("TRUNCATE sprint_audits")
    from minions.sprint_audit.store_postgres import PostgresSprintAuditStore

    yield PostgresSprintAuditStore()


def test_insert_and_read_back(store: SprintAuditStoreLike) -> None:
    a = store.insert(_audit("d1"))
    got = store.for_decision(T, "d1")
    assert got is not None and got.id == a.id
    assert got.verdict == "valid"
    assert got.prs[0]["number"] == 7 and got.prs[0]["classes"] == ["code"]
    assert got.reasons[0]["code"] == "valid" and got.reasons[0]["prs"] == [7]
    assert store.for_decision(OTHER, "d1") is None


def test_a_second_insert_keeps_the_first(store: SprintAuditStoreLike) -> None:
    first = store.insert(_audit("d1"))
    again = store.insert(_audit("d1", at=NOW + timedelta(hours=1)))
    assert again.id == first.id
    assert store.latest(T, "demo") is not None


def test_latest_is_per_tenant_and_project(store: SprintAuditStoreLike) -> None:
    store.insert(_audit("d1"))
    newer = store.insert(_audit("d2", at=NOW + timedelta(days=7)))
    store.insert(_audit("d3", tenant=OTHER, at=NOW + timedelta(days=9)))
    got = store.latest(T, "demo")
    assert got is not None and got.id == newer.id
    assert store.latest(T, "other-project") is None


def test_factory_uses_json_without_a_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    assert isinstance(make_sprint_audit_store(tmp_path / "a.json"), SprintAuditStore)
