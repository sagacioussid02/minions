"""Postgres diagnosis store (migration ``0035_incident_diagnoses.sql``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from minions.db.connection import connect
from minions.incidents.diagnosis_store import (
    MAX_ATTEMPTS,
    RETRY_AFTER,
    DiagnosisRecord,
    by_severity,
)
from minions.incidents.models import Incident

_COLUMNS = (
    "incident_id, state, attempts, cost_usd, started_at, finished_at, result, error, posted_at"
)


class PostgresDiagnosisStore:
    def claim(
        self, candidates: list[Incident], now: datetime, reserve_usd: float
    ) -> DiagnosisRecord | None:
        with connect() as conn, conn.cursor() as cur:
            for inc in by_severity(candidates):
                # One atomic upsert per candidate: a second run racing for the
                # same incident gets no row back and moves on.
                cur.execute(
                    f"""
                    INSERT INTO incident_diagnoses
                        (incident_id, state, attempts, cost_usd, started_at)
                    VALUES (%(id)s, 'running', 1, %(usd)s, %(now)s)
                    ON CONFLICT (incident_id) DO UPDATE SET
                        state = 'running',
                        attempts = incident_diagnoses.attempts + 1,
                        cost_usd = incident_diagnoses.cost_usd + EXCLUDED.cost_usd,
                        started_at = EXCLUDED.started_at,
                        finished_at = NULL,
                        error = NULL
                    WHERE incident_diagnoses.attempts < %(max)s
                      AND incident_diagnoses.state IN ('running', 'failed')
                      AND incident_diagnoses.started_at <= %(retry)s
                    RETURNING {_COLUMNS}
                    """,
                    {
                        "id": inc.id,
                        "usd": reserve_usd,
                        "now": now,
                        "max": MAX_ATTEMPTS,
                        "retry": now - RETRY_AFTER,
                    },
                )
                row = cur.fetchone()
                if row:
                    return _record(row)
        return None

    def get(self, incident_id: str) -> DiagnosisRecord | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM incident_diagnoses WHERE incident_id = %s",
                (incident_id,),
            )
            row = cur.fetchone()
        return _record(row) if row else None

    def finish(self, rec: DiagnosisRecord) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE incident_diagnoses SET
                    state = %s, cost_usd = %s, finished_at = %s, result = %s, error = %s
                WHERE incident_id = %s
                """,
                (
                    rec.state,
                    rec.cost_usd,
                    rec.finished_at,
                    Jsonb(rec.result) if rec.result else None,
                    rec.error,
                    rec.incident_id,
                ),
            )

    def finish_with_attempts(self, rec: DiagnosisRecord) -> None:
        self.finish(rec)
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE incident_diagnoses SET attempts = %s WHERE incident_id = %s",
                (rec.attempts, rec.incident_id),
            )

    def spent_since(self, since: datetime) -> float:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM incident_diagnoses WHERE started_at >= %s",
                (since,),
            )
            row = cur.fetchone()
        return float(row[0]) if row else 0.0

    def unposted(self) -> list[DiagnosisRecord]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM incident_diagnoses "
                "WHERE state IN ('done', 'needs_human') AND posted_at IS NULL"
            )
            rows = cur.fetchall()
        return [_record(r) for r in rows]

    def mark_posted(self, incident_id: str, now: datetime) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE incident_diagnoses SET posted_at = %s WHERE incident_id = %s",
                (now, incident_id),
            )


def _record(r: tuple[Any, ...]) -> DiagnosisRecord:
    return DiagnosisRecord(
        incident_id=str(r[0]),
        state=r[1],
        attempts=int(r[2]),
        cost_usd=float(r[3]),
        started_at=r[4],
        finished_at=r[5],
        result=dict(r[6] or {}),
        error=r[7],
        posted_at=r[8],
    )
