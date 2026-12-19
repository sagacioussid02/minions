"""Postgres direction store (migration ``0045_project_direction.sql``)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from minions.db.connection import connect
from minions.direction.model import DirectionRecord, DirectionStatus, ProjectDirection
from minions.direction.store import PENDING, DirectionConflictError

_COLUMNS = (
    "id, tenant_id, project, version, status, body, decision_id, meeting_run_id, "
    "created_at, approved_at, superseded_at"
)


def _record(r: Any) -> DirectionRecord:
    body = r[5] if isinstance(r[5], dict) else json.loads(r[5])
    return DirectionRecord(
        id=r[0],
        tenant_id=str(r[1]),
        project=r[2],
        version=r[3],
        status=r[4],
        body=ProjectDirection.model_validate(body),
        decision_id=r[6],
        meeting_run_id=r[7],
        created_at=r[8],
        approved_at=r[9],
        superseded_at=r[10],
    )


class PostgresDirectionStore:
    def get(self, direction_id: UUID | str) -> DirectionRecord | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM project_directions WHERE id = %s", (str(direction_id),)
            )
            r = cur.fetchone()
        return _record(r) if r else None

    def history(self, tenant_id: str, project: str) -> list[DirectionRecord]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM project_directions "
                "WHERE tenant_id = %s AND project = %s ORDER BY version DESC",
                (tenant_id, project),
            )
            return [_record(r) for r in cur.fetchall()]

    def create(
        self,
        tenant_id: str,
        project: str,
        body: ProjectDirection,
        *,
        status: DirectionStatus = "draft",
        meeting_run_id: str | None = None,
        now: datetime | None = None,
    ) -> DirectionRecord:
        now = now or datetime.now(tz=UTC)
        first = "draft" if status == "approved" else status
        with connect() as conn, conn.cursor() as cur:
            if first in PENDING:
                cur.execute(
                    "SELECT 1 FROM project_directions WHERE tenant_id = %s AND project = %s "
                    "AND status IN ('draft', 'proposed')",
                    (tenant_id, project),
                )
                if cur.fetchone():
                    raise DirectionConflictError(f"{project} already has a direction in flight")
            cur.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM project_directions "
                "WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            row = cur.fetchone()
            version = int(row[0]) if row else 1
            rec = DirectionRecord(
                tenant_id=tenant_id, project=project, version=version, status=first,
                body=body, meeting_run_id=meeting_run_id, created_at=now,
            )  # fmt: skip
            cur.execute(
                "INSERT INTO project_directions (id, tenant_id, project, version, status, "
                "body, meeting_run_id, created_at) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s)",
                (
                    str(rec.id), tenant_id, project, version, first,
                    body.model_dump_json(), meeting_run_id, now,
                ),
            )  # fmt: skip
        if status == "approved":
            return self.approve(rec.id, now=now)
        return rec

    def update(self, record: DirectionRecord) -> DirectionRecord:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE project_directions SET body = %s::jsonb, status = %s, "
                "decision_id = %s, meeting_run_id = %s "
                "WHERE id = %s AND status IN ('draft', 'proposed')",
                (
                    record.body.model_dump_json(), record.status,
                    str(record.decision_id) if record.decision_id else None,
                    record.meeting_run_id, str(record.id),
                ),
            )  # fmt: skip
            if not cur.rowcount:
                raise ValueError("only a draft or proposed direction can change")
        got = self.get(record.id)
        if got is None:
            raise KeyError(record.id)
        return got

    def approve(self, direction_id: UUID | str, *, now: datetime | None = None) -> DirectionRecord:
        now = now or datetime.now(tz=UTC)
        target = self.get(direction_id)
        if target is None:
            raise KeyError(direction_id)
        if target.status == "approved":
            return target
        if target.status == "superseded":
            raise ValueError("a superseded direction cannot be approved")
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE project_directions SET status = 'superseded', superseded_at = %s "
                "WHERE tenant_id = %s AND project = %s AND status = 'approved'",
                (now, target.tenant_id, target.project),
            )
            cur.execute(
                "UPDATE project_directions SET status = 'approved', approved_at = %s WHERE id = %s",
                (now, str(target.id)),
            )
        got = self.get(direction_id)
        if got is None:
            raise KeyError(direction_id)
        return got
