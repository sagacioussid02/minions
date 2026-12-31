"""Postgres incident fix store (migration ``0036_incident_fixes.sql``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from minions.db.connection import connect
from minions.incidents.fix_store import FIX_RETRY_AFTER, MAX_FIX_ATTEMPTS, FixRecord

_COLUMNS = (
    "incident_id, decision_id, state, attempts, cost_usd, created_at, "
    "started_at, finished_at, pr_number, error"
)


class PostgresFixStore:
    def propose(self, rec: FixRecord) -> bool:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO incident_fixes (incident_id, decision_id, state, created_at)
                VALUES (%s, %s, 'proposed', %s)
                ON CONFLICT (incident_id) DO NOTHING
                RETURNING incident_id
                """,
                (rec.incident_id, rec.decision_id, rec.created_at),
            )
            return cur.fetchone() is not None

    def get(self, incident_id: str) -> FixRecord | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM incident_fixes WHERE incident_id = %s", (incident_id,)
            )
            row = cur.fetchone()
        return _record(row) if row else None

    def pending(self) -> list[FixRecord]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM incident_fixes WHERE state = 'proposed' "
                "OR (state IN ('running', 'failed') AND attempts < %s)",
                (MAX_FIX_ATTEMPTS,),
            )
            rows = cur.fetchall()
        return [_record(r) for r in rows]

    def claim(self, incident_id: str, now: datetime, reserve_usd: float) -> FixRecord | None:
        # One atomic update: a second run racing for the same fix gets no row.
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE incident_fixes SET
                    state = 'running',
                    attempts = attempts + 1,
                    cost_usd = cost_usd + %(usd)s,
                    started_at = %(now)s,
                    finished_at = NULL
                WHERE incident_id = %(id)s
                  AND (
                      state = 'proposed'
                      OR (state IN ('running', 'failed')
                          AND attempts < %(max)s
                          AND (started_at IS NULL OR started_at <= %(retry)s))
                  )
                RETURNING {_COLUMNS}
                """,
                {
                    "id": incident_id,
                    "usd": reserve_usd,
                    "now": now,
                    "max": MAX_FIX_ATTEMPTS,
                    "retry": now - FIX_RETRY_AFTER,
                },
            )
            row = cur.fetchone()
        return _record(row) if row else None

    def finish(self, rec: FixRecord) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE incident_fixes SET
                    state = %s, cost_usd = %s, finished_at = %s, pr_number = %s, error = %s
                WHERE incident_id = %s
                """,
                (
                    rec.state,
                    rec.cost_usd,
                    rec.finished_at,
                    rec.pr_number,
                    rec.error,
                    rec.incident_id,
                ),
            )

    def spent_since(self, since: datetime) -> float:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM incident_fixes WHERE started_at >= %s",
                (since,),
            )
            row = cur.fetchone()
        return float(row[0]) if row else 0.0


def _record(r: tuple[Any, ...]) -> FixRecord:
    return FixRecord(
        incident_id=str(r[0]),
        decision_id=str(r[1]),
        state=r[2],
        attempts=int(r[3]),
        cost_usd=float(r[4]),
        created_at=r[5],
        started_at=r[6],
        finished_at=r[7],
        pr_number=r[8],
        error=r[9],
    )
