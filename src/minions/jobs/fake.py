"""In-memory ``JobStore`` for tests (design C2).

It applies the same lifecycle rules as ``PostgresJobStore`` (shared through
``jobs.models``), so the scheduler and worker tests exercise real queue
semantics. ``tests/test_jobs_store.py`` runs one set of cases against both
stores to keep them in step. It is thread-safe, so concurrency tests can use
it too.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from minions.db.identity import stamp_run
from minions.jobs.models import (
    LOST_WORKER_ERROR,
    STALE_AFTER,
    TERMINAL_STATUSES,
    Job,
    JobKind,
    JobLostError,
    JobStatus,
    backoff_for,
    is_out_of_attempts,
)
from minions.jobs.redact import redact


class FakeJobStore:
    def __init__(self) -> None:
        self._jobs: dict[UUID, Job] = {}
        self._lock = threading.Lock()

    # ---- helpers ---------------------------------------------------------

    def all(self) -> list[Job]:
        """Every job, oldest first (tests only)."""
        with self._lock:
            return sorted((j.model_copy() for j in self._jobs.values()), key=lambda j: j.created_at)

    def get(self, job_id: UUID) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.model_copy() if job else None

    def _held(self, job_id: UUID, worker_id: str | None) -> Job:
        job = self._jobs.get(job_id)
        if job is None or job.status != JobStatus.RUNNING:
            raise JobLostError(f"job {job_id} is not running")
        if worker_id is not None and job.claimed_by != worker_id:
            raise JobLostError(f"job {job_id} is held by {job.claimed_by}, not {worker_id}")
        return job

    def _release(self, job: Job) -> None:
        job.claimed_by = None
        job.claimed_at = None
        job.heartbeat_at = None

    # ---- JobStore --------------------------------------------------------

    def enqueue(self, job: Job) -> Job:
        with self._lock:
            if job.dedupe_key is not None:
                for existing in self._jobs.values():
                    if existing.dedupe_key == job.dedupe_key and existing.is_active:
                        return existing.model_copy()
            stored = job.model_copy(deep=True)
            # Writer provenance, same as PostgresJobStore.enqueue (PR 1, D3).
            stamp_run(stored, backend="memory")
            self._jobs[stored.id] = stored
            return stored.model_copy()

    def claim_due(self, *, worker_id: str, now: datetime, limit: int = 5) -> list[Job]:
        with self._lock:
            due = sorted(
                (
                    j
                    for j in self._jobs.values()
                    if j.status == JobStatus.PENDING and j.run_at <= now
                ),
                key=lambda j: (j.run_at, j.created_at),
            )[:limit]
            for job in due:
                job.status = JobStatus.RUNNING
                job.claimed_by = worker_id
                job.claimed_at = now
                job.heartbeat_at = now
                job.attempts += 1
            return [j.model_copy() for j in due]

    def reap_stale(self, *, now: datetime, stale_after: timedelta = STALE_AFTER) -> int:
        cutoff = now - stale_after
        error = LOST_WORKER_ERROR.format(minutes=int(stale_after.total_seconds() // 60))
        reaped = 0
        with self._lock:
            for job in self._jobs.values():
                if job.status != JobStatus.RUNNING or job.heartbeat_at is None:
                    continue
                if job.heartbeat_at >= cutoff:
                    continue
                job.last_error = error
                job.outcome = None
                self._release(job)
                if is_out_of_attempts(job):
                    job.status = JobStatus.DEAD
                    job.finished_at = now
                else:
                    job.status = JobStatus.PENDING
                    job.run_at = now
                reaped += 1
        return reaped

    def heartbeat(
        self, job_id: UUID, *, worker_id: str | None = None, now: datetime | None = None
    ) -> None:
        with self._lock:
            self._held(job_id, worker_id).heartbeat_at = now or datetime.now(tz=UTC)

    def complete(
        self,
        job_id: UUID,
        outcome: str | None = None,
        *,
        worker_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        with self._lock:
            job = self._held(job_id, worker_id)
            job.status = JobStatus.SUCCEEDED
            job.outcome = outcome
            job.finished_at = now or datetime.now(tz=UTC)
            self._release(job)

    def fail(
        self,
        job_id: UUID,
        error: str,
        *,
        now: datetime,
        worker_id: str | None = None,
        final: bool = False,
    ) -> Job:
        with self._lock:
            job = self._held(job_id, worker_id)
            job.last_error = redact(error)
            job.outcome = None  # a note from an earlier attempt (e.g. a defer) no longer applies
            self._release(job)
            if final or is_out_of_attempts(job):
                job.status = JobStatus.DEAD
                job.finished_at = now
            else:
                job.status = JobStatus.PENDING
                job.run_at = now + backoff_for(job.attempts)
            return job.model_copy()

    def defer(
        self, job_id: UUID, run_at: datetime, *, reason: str, worker_id: str | None = None
    ) -> None:
        with self._lock:
            job = self._held(job_id, worker_id)
            job.status = JobStatus.PENDING
            job.run_at = run_at
            job.attempts = max(job.attempts - 1, 0)
            job.outcome = reason
            self._release(job)

    def reschedule_untouched(
        self, expected: Job, run_at: datetime, *, payload_updates: dict[str, Any] | None = None
    ) -> bool:
        with self._lock:
            job = self._jobs.get(expected.id)
            if (
                job is None
                or job.tenant_id != expected.tenant_id
                or job.status != JobStatus.PENDING
                or job.run_at != expected.run_at
                or job.attempts != 0
                or job.outcome is not None
            ):
                return False
            job.run_at = run_at
            if payload_updates:
                job.payload = {**job.payload, **payload_updates}
            return True

    def reschedule(self, job_id: UUID, run_at: datetime) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.status == JobStatus.PENDING:
                job.run_at = run_at

    def _matching(self, tenant_id: UUID, kind: JobKind | str, project: str | None) -> list[Job]:
        kind = JobKind(kind)
        return [
            j
            for j in self._jobs.values()
            if j.tenant_id == tenant_id and j.kind == kind and j.project == project
        ]

    def next_due(
        self, tenant_id: UUID, kind: JobKind | str, project: str | None = None
    ) -> Job | None:
        with self._lock:
            active = [j for j in self._matching(tenant_id, kind, project) if j.is_active]
            if not active:
                return None
            return min(active, key=lambda j: (j.run_at, j.created_at)).model_copy()

    def last_finished(
        self, tenant_id: UUID, kind: JobKind | str, project: str | None = None
    ) -> Job | None:
        with self._lock:
            done = [
                j for j in self._matching(tenant_id, kind, project) if j.status in TERMINAL_STATUSES
            ]
            if not done:
                return None
            return max(done, key=lambda j: (j.run_at, j.created_at)).model_copy()

    def recent(self, tenant_id: UUID, limit: int = 20) -> list[Job]:
        with self._lock:
            mine = [j for j in self._jobs.values() if j.tenant_id == tenant_id]
            mine.sort(key=lambda j: j.created_at, reverse=True)
            return [j.model_copy() for j in mine[:limit]]
