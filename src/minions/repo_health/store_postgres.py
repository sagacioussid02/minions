"""Postgres-backed clone-failure state (#518)."""

from __future__ import annotations

from datetime import datetime

from minions.db.connection import connect
from minions.repo_health.store import CloneFailureState, apply_failure

_COLUMNS = (
    "tenant_id, project, failures, error_signature, last_error, "
    "first_failed_at, last_failed_at, next_attempt_at"
)


def _from_row(row: tuple) -> CloneFailureState:
    return CloneFailureState(
        tenant_id=str(row[0]),
        project=str(row[1]),
        failures=int(row[2]),
        error_signature=str(row[3]),
        last_error=str(row[4]),
        first_failed_at=row[5],
        last_failed_at=row[6],
        next_attempt_at=row[7],
    )


class PostgresCloneHealthStore:
    """Backed by the ``repo_clone_failures`` table (migration 0049).

    The read-modify-write in ``record_failure`` runs in one transaction;
    planning for a tenant's projects is already serialized by the worker's
    per-tenant advisory lock, and the upsert keeps a lost race harmless
    (the loser's count is one behind for one cycle, never corrupt).
    """

    def get(self, tenant_id: str, project: str) -> CloneFailureState | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM repo_clone_failures WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            row = cur.fetchone()
        return None if row is None else _from_row(row)

    def record_failure(
        self, tenant_id: str, project: str, error: str | None, *, now: datetime
    ) -> tuple[CloneFailureState, bool]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM repo_clone_failures WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            row = cur.fetchone()
            state = None if row is None else _from_row(row)
            new_state, record = apply_failure(
                state, tenant_id=tenant_id, project=project, error=error, now=now
            )
            cur.execute(
                """
                INSERT INTO repo_clone_failures (
                    tenant_id, project, failures, error_signature, last_error,
                    first_failed_at, last_failed_at, next_attempt_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, project) DO UPDATE SET
                    failures = EXCLUDED.failures,
                    error_signature = EXCLUDED.error_signature,
                    last_error = EXCLUDED.last_error,
                    last_failed_at = EXCLUDED.last_failed_at,
                    next_attempt_at = EXCLUDED.next_attempt_at
                """,
                (
                    new_state.tenant_id,
                    new_state.project,
                    new_state.failures,
                    new_state.error_signature,
                    new_state.last_error,
                    new_state.first_failed_at,
                    new_state.last_failed_at,
                    new_state.next_attempt_at,
                ),
            )
        return new_state, record

    def clear(self, tenant_id: str, project: str) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM repo_clone_failures WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )

    def list_all(self) -> list[CloneFailureState]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM repo_clone_failures ORDER BY project")
            rows = cur.fetchall()
        return [_from_row(r) for r in rows]
