"""The job store interface (design C2).

Two implementations behave identically: ``PostgresJobStore`` (production)
and ``FakeJobStore`` (tests for the scheduler and worker). Build one through
``store_factory.make_job_store()``.

Times are passed in (``now``) rather than read from a clock, so callers and
tests control them. The one exception is ``heartbeat``, which defaults to
the current time.

Every method that finishes or moves a running job takes an optional
``worker_id``. When given, the change applies only if that worker still
holds the job; otherwise it raises ``JobLostError``. A worker whose job was
reaped as stale, and possibly reclaimed by another worker, therefore can
never overwrite the newer run's state.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from minions.jobs.models import STALE_AFTER, Job, JobKind


class JobStore(Protocol):
    def enqueue(self, job: Job) -> Job:
        """Insert ``job``. If an active job has the same ``dedupe_key``, insert
        nothing and return that existing job instead."""
        ...

    def claim_due(self, *, worker_id: str, now: datetime, limit: int = 5) -> list[Job]:
        """Atomically move up to ``limit`` due pending jobs to ``running``.

        Due means ``run_at <= now``; jobs are claimed in ``run_at`` order and
        ``attempts`` is incremented. Two concurrent callers never receive the
        same job. Unscoped: it sees every tenant (A4). The worker calls it with
        ``limit=1`` (A19).
        """
        ...

    def reap_stale(self, *, now: datetime, stale_after: timedelta = STALE_AFTER) -> int:
        """Return running jobs whose heartbeat is older than ``stale_after`` to
        ``pending``, or to ``dead`` when out of attempts. Returns the count."""
        ...

    def heartbeat(
        self, job_id: UUID, *, worker_id: str | None = None, now: datetime | None = None
    ) -> None: ...

    def complete(
        self,
        job_id: UUID,
        outcome: str | None = None,
        *,
        worker_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """running → succeeded, with an optional short ``outcome`` note (A2)."""
        ...

    def fail(
        self,
        job_id: UUID,
        error: str,
        *,
        now: datetime,
        worker_id: str | None = None,
        final: bool = False,
    ) -> Job:
        """Record a failed attempt. Retries after the backoff, or ends ``dead``.

        ``final`` ends the job ``dead`` now: for a failure a retry cannot change
        (a guardrail block), where retrying only hides it behind a later skip.

        ``error`` is redacted and truncated before it is stored (A9).
        """
        ...

    def defer(
        self, job_id: UUID, run_at: datetime, *, reason: str, worker_id: str | None = None
    ) -> None:
        """running → pending at ``run_at``, refunding the attempt (A5)."""
        ...

    def reschedule_untouched(
        self, expected: Job, run_at: datetime, *, payload_updates: dict[str, Any] | None = None
    ) -> bool:
        """Move only the same unclaimed, untouched pending job snapshot."""
        ...

    def reschedule(self, job_id: UUID, run_at: datetime) -> None:
        """Move a pending job's ``run_at`` (A6). Does nothing to other statuses."""
        ...

    def next_due(
        self, tenant_id: UUID, kind: JobKind | str, project: str | None = None
    ) -> Job | None:
        """The active (pending or running) job of that kind, earliest first (A7)."""
        ...

    def last_finished(
        self, tenant_id: UUID, kind: JobKind | str, project: str | None = None
    ) -> Job | None:
        """The latest succeeded or dead job of that kind, by ``run_at`` (A7)."""
        ...

    def recent(self, tenant_id: UUID, limit: int = 20) -> list[Job]:
        """The tenant's most recently created jobs, newest first."""
        ...
