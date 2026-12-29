"""Postgres-backed site-incident state (#532)."""

from __future__ import annotations

from minions.db.connection import connect
from minions.sentry.incidents import SiteIncident

_COLUMNS = (
    "tenant_id, project, check_path, url, status, consecutive_failures, "
    "consecutive_successes, incident_id, decision_id, task_id, expected, "
    "actual, first_failed_at, opened_at, last_failed_at, last_seen_at, "
    "failure_count, escalated_at, resolved_at, resolution, created_at, updated_at"
)


def _from_row(row: tuple) -> SiteIncident:
    return SiteIncident(
        tenant_id=str(row[0]),
        project=str(row[1]),
        check_path=str(row[2]),
        url=str(row[3]),
        status=row[4],
        consecutive_failures=int(row[5]),
        consecutive_successes=int(row[6]),
        incident_id=row[7],
        decision_id=row[8],
        task_id=row[9],
        expected=str(row[10]),
        actual=row[11],
        first_failed_at=row[12],
        opened_at=row[13],
        last_failed_at=row[14],
        last_seen_at=row[15],
        failure_count=int(row[16]),
        escalated_at=row[17],
        resolved_at=row[18],
        resolution=row[19],
        created_at=row[20],
        updated_at=row[21],
    )


class PostgresSiteIncidentStore:
    """Backed by the ``site_incidents`` table (migration 0050).

    Probes for one tenant's projects are serialized by the worker's
    per-tenant advisory lock (and the founder sweep is a single cron),
    and the upsert keeps a lost race harmless.
    """

    def get(self, tenant_id: str, project: str, check_path: str) -> SiteIncident | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM site_incidents "
                "WHERE tenant_id = %s AND project = %s AND check_path = %s",
                (tenant_id, project, check_path),
            )
            row = cur.fetchone()
        return None if row is None else _from_row(row)

    def save(self, state: SiteIncident) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO site_incidents ({_COLUMNS})
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, project, check_path) DO UPDATE SET
                    url = EXCLUDED.url,
                    status = EXCLUDED.status,
                    consecutive_failures = EXCLUDED.consecutive_failures,
                    consecutive_successes = EXCLUDED.consecutive_successes,
                    incident_id = EXCLUDED.incident_id,
                    decision_id = EXCLUDED.decision_id,
                    task_id = EXCLUDED.task_id,
                    expected = EXCLUDED.expected,
                    actual = EXCLUDED.actual,
                    first_failed_at = EXCLUDED.first_failed_at,
                    opened_at = EXCLUDED.opened_at,
                    last_failed_at = EXCLUDED.last_failed_at,
                    last_seen_at = EXCLUDED.last_seen_at,
                    failure_count = EXCLUDED.failure_count,
                    escalated_at = EXCLUDED.escalated_at,
                    resolved_at = EXCLUDED.resolved_at,
                    resolution = EXCLUDED.resolution,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    state.tenant_id,
                    state.project,
                    state.check_path,
                    state.url,
                    state.status,
                    state.consecutive_failures,
                    state.consecutive_successes,
                    str(state.incident_id) if state.incident_id else None,
                    state.decision_id,
                    state.task_id,
                    state.expected,
                    state.actual,
                    state.first_failed_at,
                    state.opened_at,
                    state.last_failed_at,
                    state.last_seen_at,
                    state.failure_count,
                    state.escalated_at,
                    state.resolved_at,
                    state.resolution,
                    state.created_at,
                    state.updated_at,
                ),
            )

    def list_all(self) -> list[SiteIncident]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM site_incidents")
            rows = cur.fetchall()
        return [_from_row(r) for r in rows]
