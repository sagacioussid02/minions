"""Postgres incident store (migration ``0032_incidents.sql``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from minions.db.connection import connect
from minions.incidents.models import Impact, Incident


class PostgresIncidentStore:
    def list_recent(self, since: datetime) -> list[Incident]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, signature, signatures, summary, severity, status, regression,
                       first_seen, last_seen, issue_number, fix_pr, lesson_id,
                       resolved_at, resolution, issue_published, issue_updated_at
                FROM incidents
                WHERE status <> 'resolved' OR resolved_at >= %s
                """,
                (since,),
            )
            rows = cur.fetchall()
            if not rows:
                return []
            ids = [r[0] for r in rows]
            cur.execute(
                """
                SELECT incident_id, tenant_id, project, kind, job_ids, sample_error,
                       first_seen, last_seen
                FROM incident_impacts
                WHERE incident_id = ANY(%s)
                """,
                (ids,),
            )
            impacts: dict[str, list[Impact]] = {}
            for r in cur.fetchall():
                impacts.setdefault(str(r[0]), []).append(
                    Impact(
                        tenant_id=str(r[1]),
                        project=r[2],
                        kind=r[3],
                        job_ids=[str(j) for j in (r[4] or [])],
                        sample_error=r[5] or "",
                        first_seen=r[6],
                        last_seen=r[7],
                    )
                )
        return [_incident(r, impacts.get(str(r[0]), [])) for r in rows]

    def save(self, incident: Incident) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO incidents
                    (id, signature, signatures, summary, severity, status, regression,
                     first_seen, last_seen, occurrences, issue_number, fix_pr, lesson_id,
                     resolved_at, resolution, issue_published, issue_updated_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (id) DO UPDATE SET
                    signatures = EXCLUDED.signatures,
                    summary = EXCLUDED.summary,
                    severity = EXCLUDED.severity,
                    status = EXCLUDED.status,
                    regression = EXCLUDED.regression,
                    first_seen = EXCLUDED.first_seen,
                    last_seen = EXCLUDED.last_seen,
                    occurrences = EXCLUDED.occurrences,
                    issue_number = EXCLUDED.issue_number,
                    fix_pr = EXCLUDED.fix_pr,
                    lesson_id = EXCLUDED.lesson_id,
                    resolved_at = EXCLUDED.resolved_at,
                    resolution = EXCLUDED.resolution,
                    issue_published = EXCLUDED.issue_published,
                    issue_updated_at = EXCLUDED.issue_updated_at,
                    updated_at = NOW()
                """,
                (
                    incident.id,
                    incident.signature,
                    incident.signatures,
                    incident.summary,
                    incident.severity,
                    incident.status,
                    incident.regression,
                    incident.first_seen,
                    incident.last_seen,
                    incident.occurrences,
                    incident.issue_number,
                    incident.fix_pr,
                    incident.lesson_id,
                    incident.resolved_at,
                    incident.resolution,
                    Jsonb(incident.issue_published) if incident.issue_published else None,
                    incident.issue_updated_at,
                ),
            )
            cur.execute("DELETE FROM incident_impacts WHERE incident_id = %s", (incident.id,))
            if incident.impacts:
                cur.executemany(
                    """
                    INSERT INTO incident_impacts
                        (incident_id, tenant_id, project, kind, job_ids, sample_error,
                         first_seen, last_seen)
                    VALUES (%s, %s, %s, %s, %s::uuid[], %s, %s, %s)
                    """,
                    [
                        (
                            incident.id,
                            i.tenant_id,
                            i.project,
                            i.kind,
                            i.job_ids,
                            i.sample_error,
                            i.first_seen,
                            i.last_seen,
                        )
                        for i in incident.impacts
                    ],
                )


def _incident(r: tuple[Any, ...], impacts: list[Impact]) -> Incident:
    return Incident(
        id=r[0] if isinstance(r[0], UUID) else UUID(str(r[0])),
        signature=r[1],
        signatures=list(r[2] or []),
        summary=r[3],
        severity=r[4],
        status=r[5],
        regression=bool(r[6]),
        first_seen=r[7],
        last_seen=r[8],
        issue_number=r[9],
        fix_pr=r[10],
        lesson_id=r[11],
        resolved_at=r[12],
        resolution=r[13],
        issue_published=r[14],
        issue_updated_at=r[15],
        impacts=impacts,
    )
