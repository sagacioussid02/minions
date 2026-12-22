"""Job store contract tests (design C1/C2), run against both stores.

Each test runs on ``FakeJobStore`` and, when ``MINIONS_TEST_DATABASE_URL``
points at a scratch Postgres, also on ``PostgresJobStore``. Running one
suite on both keeps the fake used by the scheduler and worker tests
faithful to production.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from minions.jobs import (
    Job,
    JobKind,
    JobLostError,
    JobStatus,
    execute_key,
    execute_sweep_key,
    pr_sync_key,
    ritual_key,
)
from minions.jobs.fake import FakeJobStore
from minions.jobs.models import backoff_for, dossier_analysis_key
from minions.jobs.redact import MAX_ERROR_CHARS, redact

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATION = Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0027_job_queue.sql"
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
B = UUID("bbbbbbbb-0000-0000-0000-000000000002")


def _apply_migration_and_truncate(url: str) -> None:
    import psycopg

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(MIGRATION.read_text())
        conn.execute("TRUNCATE jobs")


@pytest.fixture(params=["fake", "postgres"])
def store(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    if request.param == "fake":
        yield FakeJobStore()
        return
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL to run against Postgres")
    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    _apply_migration_and_truncate(TEST_DB)
    from minions.jobs.store_postgres import PostgresJobStore

    yield PostgresJobStore()


def _job(**overrides: Any) -> Job:
    base: dict[str, Any] = {
        "tenant_id": A,
        "project": "demo-site",
        "kind": JobKind.WEEKLY_PLANNING,
        "run_at": T0,
        "created_at": T0 - timedelta(hours=1),
    }
    base.update(overrides)
    return Job(**base)


def _claim_one(store: Any, now: datetime = T0, worker: str = "w1") -> Job:
    claimed = store.claim_due(worker_id=worker, now=now, limit=1)
    assert len(claimed) == 1
    return claimed[0]


# ---- enqueue / dedupe ----------------------------------------------------


def test_enqueue_round_trips_every_field(store: Any) -> None:
    job = _job(dedupe_key="k", payload={"decision_id": "d1"}, max_attempts=4)
    stored = store.enqueue(job)
    assert stored.id == job.id
    assert stored.status is JobStatus.PENDING
    assert stored.payload == {"decision_id": "d1"}
    assert stored.max_attempts == 4
    assert stored.run_at == T0


def test_dedupe_conflict_returns_the_existing_job(store: Any) -> None:
    first = store.enqueue(_job(dedupe_key="k"))
    second = store.enqueue(_job(dedupe_key="k", run_at=T0 + timedelta(hours=3)))
    assert second.id == first.id
    assert second.run_at == T0
    assert len(store.recent(A)) == 1


def test_dedupe_covers_running_jobs(store: Any) -> None:
    first = store.enqueue(_job(dedupe_key="k"))
    _claim_one(store)
    assert store.enqueue(_job(dedupe_key="k")).id == first.id


def test_dedupe_covers_jobs_waiting_to_retry(store: Any) -> None:
    """A1: a retry-waiting job is pending, so it still blocks duplicates."""
    first = store.enqueue(_job(dedupe_key="k"))
    store.fail(_claim_one(store).id, "boom", now=T0)
    assert store.enqueue(_job(dedupe_key="k")).id == first.id


def test_a_new_job_is_allowed_once_the_old_one_finished(store: Any) -> None:
    first = store.enqueue(_job(dedupe_key="k"))
    store.complete(_claim_one(store).id, now=T0)
    second = store.enqueue(_job(dedupe_key="k"))
    assert second.id != first.id
    assert second.status is JobStatus.PENDING


def test_jobs_without_a_dedupe_key_never_conflict(store: Any) -> None:
    store.enqueue(_job())
    store.enqueue(_job())
    assert len(store.recent(A)) == 2


# ---- claim ---------------------------------------------------------------------


def test_future_jobs_are_not_claimed(store: Any) -> None:
    store.enqueue(_job(run_at=T0 + timedelta(minutes=1)))
    assert store.claim_due(worker_id="w1", now=T0) == []


def test_claims_come_in_run_at_order_and_respect_the_limit(store: Any) -> None:
    late = store.enqueue(_job(run_at=T0 - timedelta(minutes=1)))
    early = store.enqueue(_job(run_at=T0 - timedelta(minutes=9)))
    store.enqueue(_job(run_at=T0 + timedelta(minutes=9)))  # not due

    first = store.claim_due(worker_id="w1", now=T0, limit=1)
    assert [j.id for j in first] == [early.id]
    second = store.claim_due(worker_id="w1", now=T0, limit=5)
    assert [j.id for j in second] == [late.id]


def test_claim_marks_running_and_counts_the_attempt(store: Any) -> None:
    store.enqueue(_job())
    job = _claim_one(store, worker="gha-123")
    assert job.status is JobStatus.RUNNING
    assert job.attempts == 1
    assert job.claimed_by == "gha-123"
    assert job.claimed_at == T0
    assert job.heartbeat_at == T0


def test_a_claimed_job_is_not_claimed_again(store: Any) -> None:
    store.enqueue(_job())
    _claim_one(store)
    assert store.claim_due(worker_id="w2", now=T0 + timedelta(minutes=1)) == []


# ---- fail / backoff / dead -----------------------------------------------------


def test_failures_back_off_then_go_dead(store: Any) -> None:
    store.enqueue(_job())

    job = store.fail(_claim_one(store).id, "first", now=T0)
    assert job.status is JobStatus.PENDING
    assert job.run_at == T0 + timedelta(minutes=5)
    assert job.last_error == "first"

    t1 = T0 + timedelta(minutes=5)
    job = store.fail(_claim_one(store, now=t1).id, "second", now=t1)
    assert job.status is JobStatus.PENDING
    assert job.run_at == t1 + timedelta(minutes=30)

    t2 = t1 + timedelta(minutes=30)
    job = store.fail(_claim_one(store, now=t2).id, "third", now=t2)
    assert job.status is JobStatus.DEAD
    assert job.attempts == 3
    assert job.finished_at == t2
    assert job.last_error == "third"
    assert store.claim_due(worker_id="w1", now=t2 + timedelta(days=1)) == []


def test_the_two_hour_step_applies_with_more_attempts(store: Any) -> None:
    store.enqueue(_job(max_attempts=4))
    now = T0
    for _ in range(2):
        job = store.fail(_claim_one(store, now=now).id, "x", now=now)
        now = job.run_at
    job = store.fail(_claim_one(store, now=now).id, "x", now=now)
    assert job.status is JobStatus.PENDING
    assert job.run_at == now + timedelta(hours=2)


def test_stored_errors_are_redacted(store: Any) -> None:
    store.enqueue(_job())
    job = store.fail(_claim_one(store).id, "push failed: ghs_" + "a" * 36 + " rejected", now=T0)
    assert job.last_error == "push failed: ghs_*** rejected"


# ---- complete / defer / ownership --------------------------------------------


def test_complete_records_the_outcome(store: Any) -> None:
    store.enqueue(_job())
    job = _claim_one(store)
    store.complete(job.id, "skipped: proposal pending", worker_id="w1", now=T0)
    done = store.last_finished(A, JobKind.WEEKLY_PLANNING, "demo-site")
    assert done is not None
    assert done.status is JobStatus.SUCCEEDED
    assert done.outcome == "skipped: proposal pending"
    assert done.claimed_by is None


def test_another_worker_cannot_finish_a_job_it_does_not_hold(store: Any) -> None:
    store.enqueue(_job())
    job = _claim_one(store, worker="w1")
    with pytest.raises(JobLostError):
        store.complete(job.id, worker_id="w2", now=T0)
    with pytest.raises(JobLostError):
        store.fail(job.id, "x", now=T0, worker_id="w2")
    with pytest.raises(JobLostError):
        store.heartbeat(job.id, worker_id="w2")


def test_a_finished_job_cannot_be_finished_again(store: Any) -> None:
    store.enqueue(_job())
    job = _claim_one(store)
    store.complete(job.id, now=T0)
    with pytest.raises(JobLostError):
        store.complete(job.id, now=T0)


def test_defer_refunds_the_attempt(store: Any) -> None:
    store.enqueue(_job())
    job = _claim_one(store)
    later = T0 + timedelta(minutes=2)
    store.defer(job.id, later, reason="deferred: execute lock busy", worker_id="w1")
    pending = store.next_due(A, JobKind.WEEKLY_PLANNING, "demo-site")
    assert pending is not None
    assert pending.status is JobStatus.PENDING
    assert pending.attempts == 0
    assert pending.run_at == later
    assert pending.outcome == "deferred: execute lock busy"


def test_a_failure_clears_a_note_left_by_an_earlier_defer(store: Any) -> None:
    store.enqueue(_job())
    store.defer(_claim_one(store).id, T0, reason="deferred: execute lock busy")
    job = store.fail(_claim_one(store).id, "boom", now=T0)
    assert job.outcome is None
    assert job.last_error == "boom"


def test_reaping_clears_a_note_left_by_an_earlier_defer(store: Any) -> None:
    store.enqueue(_job())
    store.defer(_claim_one(store).id, T0, reason="deferred: execute lock busy")
    _claim_one(store)
    store.reap_stale(now=T0 + timedelta(minutes=16))
    job = store.next_due(A, JobKind.WEEKLY_PLANNING, "demo-site")
    assert job is not None
    assert job.outcome is None


# ---- heartbeat / reap ----------------------------------------------------------


def test_stale_running_jobs_are_reaped_with_the_attempt_kept(store: Any) -> None:
    store.enqueue(_job())
    _claim_one(store)
    now = T0 + timedelta(minutes=16)
    assert store.reap_stale(now=now) == 1
    job = store.next_due(A, JobKind.WEEKLY_PLANNING, "demo-site")
    assert job is not None
    assert job.status is JobStatus.PENDING
    assert job.attempts == 1
    assert job.run_at == now
    assert job.last_error is not None
    assert "no heartbeat" in job.last_error


def test_a_recent_heartbeat_prevents_reaping(store: Any) -> None:
    store.enqueue(_job())
    job = _claim_one(store)
    store.heartbeat(job.id, worker_id="w1", now=T0 + timedelta(minutes=10))
    assert store.reap_stale(now=T0 + timedelta(minutes=16)) == 0


def test_a_reaped_job_out_of_attempts_goes_dead(store: Any) -> None:
    store.enqueue(_job(max_attempts=1))
    _claim_one(store)
    assert store.reap_stale(now=T0 + timedelta(minutes=16)) == 1
    dead = store.last_finished(A, JobKind.WEEKLY_PLANNING, "demo-site")
    assert dead is not None
    assert dead.status is JobStatus.DEAD


def test_the_original_worker_cannot_finish_a_reaped_job(store: Any) -> None:
    store.enqueue(_job())
    job = _claim_one(store, worker="w1")
    store.reap_stale(now=T0 + timedelta(minutes=16))
    _claim_one(store, now=T0 + timedelta(minutes=17), worker="w2")
    with pytest.raises(JobLostError):
        store.complete(job.id, worker_id="w1", now=T0)


# ---- reschedule / reads --------------------------------------------------------


def test_reschedule_moves_only_pending_jobs(store: Any) -> None:
    pending = store.enqueue(_job(project="a"))
    store.reschedule(pending.id, T0 + timedelta(hours=1))
    assert store.next_due(A, JobKind.WEEKLY_PLANNING, "a").run_at == T0 + timedelta(hours=1)

    store.enqueue(_job(project="b", run_at=T0 - timedelta(hours=2)))
    running = _claim_one(store)
    store.reschedule(running.id, T0 + timedelta(hours=5))
    assert store.next_due(A, JobKind.WEEKLY_PLANNING, "b").run_at == T0 - timedelta(hours=2)


def test_promote_matches_the_original_unclaimed_job_and_preserves_defer(store: Any) -> None:
    pending = store.enqueue(_job(payload={"source": "scheduler"}))
    assert store.reschedule_untouched(
        pending, T0 - timedelta(minutes=1), payload_updates={"first_plan_evidence_recheck": True}
    )
    assert not store.reschedule_untouched(pending, T0, payload_updates={"stale_write": True})
    running = _claim_one(store)
    assert running.id == pending.id
    assert running.payload == {"source": "scheduler", "first_plan_evidence_recheck": True}
    assert not store.reschedule_untouched(running, T0)
    store.defer(running.id, T0, reason="wait", worker_id=running.claimed_by)
    current = store.next_due(A, JobKind.WEEKLY_PLANNING, pending.project)
    assert current is not None and current.attempts == 0
    assert not store.reschedule_untouched(current, T0 - timedelta(minutes=1))


def test_reads_are_filtered_by_tenant_kind_and_project(store: Any) -> None:
    store.enqueue(_job(tenant_id=A, project="p1"))
    store.enqueue(_job(tenant_id=A, project="p2", run_at=T0 - timedelta(hours=1)))
    store.enqueue(_job(tenant_id=A, project="p1", kind=JobKind.SCRUM))
    store.enqueue(_job(tenant_id=B, project="p1"))
    store.enqueue(_job(tenant_id=A, project=None, kind=JobKind.PR_SYNC))

    assert store.next_due(A, JobKind.WEEKLY_PLANNING, "p2").project == "p2"
    assert store.next_due(A, JobKind.PR_SYNC).project is None
    assert store.next_due(A, JobKind.PR_SYNC, "p1") is None
    assert store.next_due(B, JobKind.SCRUM, "p1") is None
    assert len(store.recent(A)) == 4
    assert len(store.recent(B)) == 1
    assert len(store.recent(A, limit=2)) == 2


def test_recent_is_newest_first(store: Any) -> None:
    old = store.enqueue(_job(created_at=T0 - timedelta(days=2)))
    new = store.enqueue(_job(created_at=T0))
    assert [j.id for j in store.recent(A)] == [new.id, old.id]


def test_last_finished_picks_the_latest_run(store: Any) -> None:
    for minutes in (30, 10):
        store.enqueue(_job(run_at=T0 - timedelta(minutes=minutes)))
        store.complete(_claim_one(store).id, now=T0)
    latest = store.last_finished(A, JobKind.WEEKLY_PLANNING, "demo-site")
    assert latest is not None
    assert latest.run_at == T0 - timedelta(minutes=10)


# ---- pure helpers --------------------------------------------------------------


def test_backoff_schedule() -> None:
    assert [backoff_for(n) for n in (1, 2, 3, 9)] == [
        timedelta(minutes=5),
        timedelta(minutes=30),
        timedelta(hours=2),
        timedelta(hours=2),
    ]


def test_dedupe_keys_are_pinned() -> None:
    """web/lib/jobs.ts mirrors these strings; changing one breaks dedupe."""
    d = UUID("dddddddd-0000-0000-0000-000000000004")
    assert ritual_key(A, "demo-site", JobKind.WEEKLY_PLANNING) == (f"{A}:demo-site:weekly_planning")
    assert ritual_key(A, "demo-site", "scrum") == f"{A}:demo-site:scrum"
    assert execute_key(A, d) == f"{A}:execute_approved:{d}"
    assert execute_sweep_key(A) == f"{A}:execute_approved:sweep"
    assert pr_sync_key(A) == f"{A}:pr_sync"
    assert dossier_analysis_key(A, "demo-site") == f"{A}:demo-site:dossier_analysis"
    assert (
        dossier_analysis_key(A, "demo-site", onboarding=True)
        == f"{A}:demo-site:dossier_analysis:onboarding"
    )
    with pytest.raises(ValueError, match="not a ritual kind"):
        ritual_key(A, "p", JobKind.PR_SYNC)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("token ghp_" + "A" * 36, "token ghp_***"),
        ("ghp_" + "A" * 36, "ghp_***"),
        ("ghs_" + "b" * 36, "ghs_***"),
        ("github_pat_" + "c" * 40, "github_pat_***"),
        ("key sk-ant-api03-" + "d" * 40, "key sk-ant-***"),
        ("Authorization: Bearer eyJhbGciOi.abc.def", "Authorization: Bearer ***"),
        (
            "connect postgresql://neondb_owner:s3cret@ep-x.neon.tech/neondb failed",
            "connect postgresql://***:***@ep-x.neon.tech/neondb failed",
        ),
        (
            "fatal: https://x-access-token:ghs_tok123@github.com/o/r",
            "fatal: https://***:***@github.com/o/r",
        ),
        ("plain error, nothing secret", "plain error, nothing secret"),
    ],
)
def test_redact_masks_credentials(raw: str, expected: str) -> None:
    assert redact(raw) == expected


def test_redact_truncates() -> None:
    out = redact("x" * 5000)
    assert len(out) == MAX_ERROR_CHARS
    assert out.endswith("[truncated]")


def test_new_jobs_get_distinct_ids() -> None:
    assert _job().id != _job().id
    assert isinstance(uuid4(), UUID)
