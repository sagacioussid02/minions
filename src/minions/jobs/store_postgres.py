"""Postgres ``JobStore`` (design C1/C2), backed by the ``jobs`` table.

Each state change is one guarded UPDATE, so concurrent workers are settled
by the database:

* ``claim_due`` claims with ``FOR UPDATE SKIP LOCKED``: two workers never
  receive the same row.
* ``enqueue`` relies on the partial unique index: a second active job with
  the same dedupe key cannot exist.
* Finishing a job requires it to still be ``running`` (and held by the
  calling worker when ``worker_id`` is given). A late worker whose job was
  reaped gets ``JobLostError`` instead of overwriting the newer run.

The lifecycle rules (backoff, out-of-attempts) come from ``jobs.models``,
shared with ``FakeJobStore``. Writes stamp ``tenant_id`` explicitly.
``claim_due`` and ``reap_stale`` run unscoped (amendment A4).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from minions.db.connection import connect
from minions.db.identity import stamp_run
from minions.jobs.models import (
    BACKOFF,
    LOST_WORKER_ERROR,
    STALE_AFTER,
    Job,
    JobKind,
    JobLostError,
)
from minions.jobs.redact import redact

_COLUMNS = (
    "id, tenant_id, project, kind, run_at, status, attempts, max_attempts, dedupe_key, "
    "payload, last_error, outcome, claimed_by, claimed_at, heartbeat_at, created_at, "
    "finished_at, writer_fleet, writer_commit, writer_db"
)
_FIELDS = [c.strip() for c in _COLUMNS.split(",")]

# Backoff as SQL: the n-th failed attempt waits BACKOFF[min(n, len) - 1].
_BACKOFF_SECONDS = [int(d.total_seconds()) for d in BACKOFF]


def _row_to_job(row: tuple[Any, ...]) -> Job:
    data = dict(zip(_FIELDS, row, strict=True))
    payload = data["payload"]
    data["payload"] = payload if isinstance(payload, dict) else json.loads(payload or "{}")
    return Job.model_validate(data)


def _held_clause(worker_id: str | None) -> tuple[str, tuple[Any, ...]]:
    if worker_id is None:
        return "status = 'running'", ()
    return "status = 'running' AND claimed_by = %s", (worker_id,)


class PostgresJobStore:
    def enqueue(self, job: Job) -> Job:
        # Writer provenance (One Source of Truth PR 1, D3): the row names
        # the fleet/commit/database fingerprint that queued it (migration
        # 0052). Claim provenance is claimed_by; execution provenance is
        # the job's run record (the worker starts it with the job's id).
        stamp_run(job, backend="postgres")
        # ON CONFLICT DO NOTHING against the partial dedupe index, then read the
        # active job. The active job could finish between the two statements; if
        # so, insert again (a new job is then legitimately allowed).
        for _ in range(3):
            with connect() as conn, conn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO jobs (
                        id, tenant_id, project, kind, run_at, status, attempts,
                        max_attempts, dedupe_key, payload, created_at,
                        writer_fleet, writer_commit, writer_db
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (dedupe_key)
                        WHERE dedupe_key IS NOT NULL AND status IN ('pending', 'running')
                        DO NOTHING
                    RETURNING {_COLUMNS}
                    """,
                    (
                        str(job.id),
                        str(job.tenant_id),
                        job.project,
                        job.kind.value,
                        job.run_at,
                        job.status.value,
                        job.attempts,
                        job.max_attempts,
                        job.dedupe_key,
                        Jsonb(job.payload),
                        job.created_at,
                        job.writer_fleet,
                        job.writer_commit,
                        job.writer_db,
                    ),
                )
                row = cur.fetchone()
                if row is not None:
                    return _row_to_job(row)
                cur.execute(
                    f"""
                    SELECT {_COLUMNS} FROM jobs
                    WHERE dedupe_key = %s AND status IN ('pending', 'running')
                    """,
                    (job.dedupe_key,),
                )
                existing = cur.fetchone()
                if existing is not None:
                    return _row_to_job(existing)
        raise RuntimeError(f"could not enqueue job with dedupe_key {job.dedupe_key!r}")

    def claim_due(self, *, worker_id: str, now: datetime, limit: int = 5) -> list[Job]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE jobs SET
                    status = 'running',
                    claimed_by = %s,
                    claimed_at = %s,
                    heartbeat_at = %s,
                    attempts = attempts + 1
                WHERE id IN (
                    SELECT id FROM jobs
                    WHERE status = 'pending' AND run_at <= %s
                    ORDER BY run_at, created_at
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING {_COLUMNS}
                """,
                (worker_id, now, now, now, limit),
            )
            rows = cur.fetchall()
        jobs = [_row_to_job(r) for r in rows]
        return sorted(jobs, key=lambda j: (j.run_at, j.created_at))

    def reap_stale(self, *, now: datetime, stale_after: timedelta = STALE_AFTER) -> int:
        error = LOST_WORKER_ERROR.format(minutes=int(stale_after.total_seconds() // 60))
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE jobs SET
                    status = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'pending' END,
                    run_at = CASE WHEN attempts >= max_attempts THEN run_at ELSE %s END,
                    finished_at = CASE WHEN attempts >= max_attempts THEN %s ELSE NULL END,
                    last_error = %s,
                    outcome = NULL,
                    claimed_by = NULL,
                    claimed_at = NULL,
                    heartbeat_at = NULL
                WHERE status = 'running' AND heartbeat_at < %s
                """,
                (now, now, error, now - stale_after),
            )
            return cur.rowcount

    def heartbeat(
        self, job_id: UUID, *, worker_id: str | None = None, now: datetime | None = None
    ) -> None:
        held, params = _held_clause(worker_id)
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"UPDATE jobs SET heartbeat_at = %s WHERE id = %s AND {held}",
                (now or datetime.now(tz=UTC), str(job_id), *params),
            )
            if cur.rowcount == 0:
                raise JobLostError(f"job {job_id} is no longer held")

    def complete(
        self,
        job_id: UUID,
        outcome: str | None = None,
        *,
        worker_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        held, params = _held_clause(worker_id)
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE jobs SET
                    status = 'succeeded', outcome = %s, finished_at = %s,
                    claimed_by = NULL, claimed_at = NULL, heartbeat_at = NULL
                WHERE id = %s AND {held}
                """,
                (outcome, now or datetime.now(tz=UTC), str(job_id), *params),
            )
            if cur.rowcount == 0:
                raise JobLostError(f"job {job_id} is no longer held")

    def fail(
        self,
        job_id: UUID,
        error: str,
        *,
        now: datetime,
        worker_id: str | None = None,
        final: bool = False,
    ) -> Job:
        held, params = _held_clause(worker_id)
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE jobs SET
                    status = CASE WHEN (attempts >= max_attempts OR %s::bool) THEN 'dead' ELSE 'pending' END,
                    run_at = CASE
                        WHEN (attempts >= max_attempts OR %s::bool) THEN run_at
                        ELSE %s + make_interval(secs => (%s::int[])[
                            LEAST(GREATEST(attempts, 1), %s)
                        ])
                    END,
                    finished_at = CASE WHEN (attempts >= max_attempts OR %s::bool) THEN %s ELSE NULL END,
                    last_error = %s,
                    outcome = NULL,
                    claimed_by = NULL, claimed_at = NULL, heartbeat_at = NULL
                WHERE id = %s AND {held}
                RETURNING {_COLUMNS}
                """,
                (
                    final,
                    final,
                    now,
                    _BACKOFF_SECONDS,
                    len(_BACKOFF_SECONDS),
                    final,
                    now,
                    redact(error),
                    str(job_id),
                    *params,
                ),
            )
            row = cur.fetchone()
        if row is None:
            raise JobLostError(f"job {job_id} is no longer held")
        return _row_to_job(row)

    def defer(
        self, job_id: UUID, run_at: datetime, *, reason: str, worker_id: str | None = None
    ) -> None:
        held, params = _held_clause(worker_id)
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE jobs SET
                    status = 'pending', run_at = %s, attempts = GREATEST(attempts - 1, 0),
                    outcome = %s, claimed_by = NULL, claimed_at = NULL, heartbeat_at = NULL
                WHERE id = %s AND {held}
                """,
                (run_at, reason, str(job_id), *params),
            )
            if cur.rowcount == 0:
                raise JobLostError(f"job {job_id} is no longer held")

    def get(self, job_id: UUID) -> Job | None:
        """One job by id (diagnostics and tests; not part of the C2 contract)."""
        with connect() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM jobs WHERE id = %s", (str(job_id),))
            row = cur.fetchone()
        return _row_to_job(row) if row else None

    def reschedule_untouched(
        self, expected: Job, run_at: datetime, *, payload_updates: dict[str, Any] | None = None
    ) -> bool:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """UPDATE jobs SET run_at = %s, payload = payload || %s::jsonb
                   WHERE id = %s AND tenant_id = %s AND run_at = %s
                     AND status = 'pending' AND attempts = 0 AND outcome IS NULL""",
                (
                    run_at,
                    Jsonb(payload_updates or {}),
                    str(expected.id),
                    str(expected.tenant_id),
                    expected.run_at,
                ),
            )
            return cur.rowcount == 1

    def reschedule(self, job_id: UUID, run_at: datetime) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE jobs SET run_at = %s WHERE id = %s AND status = 'pending'",
                (run_at, str(job_id)),
            )

    def next_due(
        self, tenant_id: UUID, kind: JobKind | str, project: str | None = None
    ) -> Job | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_COLUMNS} FROM jobs
                WHERE tenant_id = %s AND kind = %s AND project IS NOT DISTINCT FROM %s
                  AND status IN ('pending', 'running')
                ORDER BY run_at, created_at
                LIMIT 1
                """,
                (str(tenant_id), JobKind(kind).value, project),
            )
            row = cur.fetchone()
        return _row_to_job(row) if row else None

    def last_finished(
        self, tenant_id: UUID, kind: JobKind | str, project: str | None = None
    ) -> Job | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_COLUMNS} FROM jobs
                WHERE tenant_id = %s AND kind = %s AND project IS NOT DISTINCT FROM %s
                  AND status IN ('succeeded', 'dead')
                ORDER BY run_at DESC, created_at DESC
                LIMIT 1
                """,
                (str(tenant_id), JobKind(kind).value, project),
            )
            row = cur.fetchone()
        return _row_to_job(row) if row else None

    def recent(self, tenant_id: UUID, limit: int = 20) -> list[Job]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_COLUMNS} FROM jobs
                WHERE tenant_id = %s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (str(tenant_id), limit),
            )
            rows = cur.fetchall()
        return [_row_to_job(r) for r in rows]
