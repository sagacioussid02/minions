"""Job store guarantees that only a real Postgres can prove (design C1/C2).

These need ``MINIONS_TEST_DATABASE_URL`` pointing at a scratch database (a
local Postgres or a throwaway Neon branch). CI has no database and gets no
new secrets, so they are skipped there, and each store PR pastes a passing
run instead.
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from minions.jobs import Job, JobKind

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")

MIGRATION = Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0027_job_queue.sql"
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
B = UUID("bbbbbbbb-0000-0000-0000-000000000002")
RLS_ROLE = "jobs_rls_tester"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> object:
    import psycopg

    assert TEST_DB is not None
    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(MIGRATION.read_text())
        conn.execute("TRUNCATE jobs")
    from minions.jobs.store_postgres import PostgresJobStore

    return PostgresJobStore()


def _job(**overrides: object) -> Job:
    base: dict[str, object] = {
        "tenant_id": A,
        "project": "p",
        "kind": JobKind.WEEKLY_PLANNING,
        "run_at": T0,
    }
    base.update(overrides)
    return Job(**base)  # type: ignore[arg-type]


def test_migration_is_idempotent(store: object) -> None:
    import psycopg

    assert TEST_DB is not None
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(MIGRATION.read_text())
        conn.execute(MIGRATION.read_text())


def test_concurrent_claimers_never_get_the_same_job(store: object) -> None:
    from minions.jobs.store_postgres import PostgresJobStore

    assert isinstance(store, PostgresJobStore)
    for i in range(60):
        store.enqueue(_job(project=f"p{i}"))

    claimed: dict[str, list[UUID]] = {}
    start = threading.Barrier(6)

    def worker(name: str) -> None:
        mine: list[UUID] = []
        start.wait()
        while True:
            batch = store.claim_due(worker_id=name, now=T0, limit=1)
            if not batch:
                break
            mine.extend(j.id for j in batch)
        claimed[name] = mine

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    every = [job_id for ids in claimed.values() for job_id in ids]
    assert len(every) == 60
    assert len(set(every)) == 60, "a job was claimed by two workers"
    assert sum(1 for ids in claimed.values() if ids) > 1, "the claim never ran concurrently"


def test_concurrent_enqueue_of_one_key_leaves_one_active_job(store: object) -> None:
    from minions.jobs.store_postgres import PostgresJobStore

    assert isinstance(store, PostgresJobStore)
    results: list[UUID] = []
    lock = threading.Lock()
    start = threading.Barrier(8)

    def enqueue() -> None:
        start.wait()
        job = store.enqueue(_job(dedupe_key="same"))
        with lock:
            results.append(job.id)

    threads = [threading.Thread(target=enqueue) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(set(results)) == 1, "callers saw different jobs for one dedupe key"
    assert len(store.recent(A)) == 1


def test_a_tenant_scoped_session_sees_only_its_own_jobs(store: object) -> None:
    """RLS. A superuser bypasses RLS, so this runs as an ordinary role, like
    prod's minions_app."""
    import psycopg

    from minions.jobs.store_postgres import PostgresJobStore

    assert isinstance(store, PostgresJobStore)
    store.enqueue(_job(tenant_id=A))
    store.enqueue(_job(tenant_id=B))

    assert TEST_DB is not None
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (RLS_ROLE,)).fetchone()
        if not exists:
            conn.execute(f"CREATE ROLE {RLS_ROLE} NOLOGIN NOBYPASSRLS")
        conn.execute(f"GRANT SELECT, INSERT, UPDATE ON jobs TO {RLS_ROLE}")

    with psycopg.connect(TEST_DB) as conn, conn.cursor() as cur:
        cur.execute(f"SET ROLE {RLS_ROLE}")
        cur.execute("SELECT count(*) FROM jobs")
        assert cur.fetchone() == (2,), "unscoped sessions (the claim) see every tenant"

        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (str(A),))
        cur.execute("SELECT DISTINCT tenant_id FROM jobs")
        assert cur.fetchall() == [(A,)]

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(
                "INSERT INTO jobs (tenant_id, kind, run_at) VALUES (%s, 'pr_sync', %s)",
                (str(B), T0),
            )


def test_a_scoped_store_reads_only_its_tenant(store: object) -> None:
    """The handlers' path: tenant_scope sets the GUC on every connection."""
    from minions.db.connection import tenant_scope
    from minions.jobs.store_postgres import PostgresJobStore

    assert isinstance(store, PostgresJobStore)
    store.enqueue(_job(tenant_id=A))
    store.enqueue(_job(tenant_id=B))
    with tenant_scope(str(A)):
        # The test database user is a superuser, which bypasses RLS; the filter
        # in recent() still keeps tenants apart on its own.
        assert {j.tenant_id for j in store.recent(A)} == {A}
        assert store.recent(B) and all(j.tenant_id == B for j in store.recent(B))


def test_backoff_is_computed_in_sql(store: object) -> None:
    from minions.jobs.store_postgres import PostgresJobStore

    assert isinstance(store, PostgresJobStore)
    store.enqueue(_job())
    job = store.claim_due(worker_id="w", now=T0, limit=1)[0]
    failed = store.fail(job.id, "x", now=T0)
    assert failed.run_at - T0 == timedelta(minutes=5)
