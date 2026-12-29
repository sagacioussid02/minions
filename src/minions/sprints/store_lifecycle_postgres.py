"""Postgres-backed sprint lifecycle store (PR 5 task 2).

Implements the SprintStore contract against migration 0053. Number
allocation happens inside the creation transaction: the per-project
sequence row is locked (``SELECT … FOR UPDATE`` via the upsert), the
one-pending rule is checked under the same lock, and sprint + revision
+ receipt land together — a failed creation burns no number (gate §5).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from minions.db.connection import connect
from minions.db.identity import writer_payload
from minions.sprints.lifecycle import (
    PENDING,
    Sprint,
    SprintRevision,
    SprintTransition,
    SprintTransitionError,
    tenant_key,
)


def _ts(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _sprint_from_row(row: dict[str, Any]) -> Sprint:
    return Sprint(
        sprint_id=row["sprint_id"]
        if isinstance(row["sprint_id"], UUID)
        else UUID(str(row["sprint_id"])),
        tenant_id=row["tenant_id"] or None,
        project_key=str(row["project_key"]),
        display_number=int(row["display_number"]),
        state=str(row["state"]),
        window_start=_ts(row["window_start"]),
        window_end=_ts(row["window_end"]),
        cadence=row["cadence"],
        timezone=row["timezone"],
        blocked=row["blocked"] if isinstance(row["blocked"], dict) else None,
        current_revision_id=UUID(str(row["current_revision_id"]))
        if row["current_revision_id"]
        else None,
        approved_revision_id=UUID(str(row["approved_revision_id"]))
        if row["approved_revision_id"]
        else None,
        decision_id=row["decision_id"],
        closed_at=_ts(row["closed_at"]),
        close_reason=row["close_reason"],
        report_id=row["report_id"],
        kpi_verdict=row["kpi_verdict"],
        idempotency_key=str(row["idempotency_key"]),
        payload=row["payload"] if isinstance(row["payload"], dict) else {},
        created_at=_ts(row["created_at"]),
        updated_at=_ts(row["updated_at"]),
    )


_SPRINT_COLS = (
    "sprint_id, tenant_id, project_key, display_number, window_start, window_end,"
    " cadence, timezone, state, blocked, current_revision_id, approved_revision_id,"
    " decision_id, closed_at, close_reason, report_id, kpi_verdict, idempotency_key,"
    " payload, created_at, updated_at"
)


class PostgresSprintStore:
    """SprintStore over Postgres (migration 0053)."""

    def create_with_number(
        self,
        *,
        tenant_id: str | None,
        project_key: str,
        idempotency_key: str,
        sprint: Sprint,
        revision: SprintRevision,
        receipt: SprintTransition,
        first_number: int,
    ) -> tuple[Sprint, bool]:
        tkey = tenant_key(tenant_id)
        stamp = writer_payload(backend="postgres")
        with connect() as conn, conn.cursor() as cur:
            # Lock the project's sequence row for the allocation.
            cur.execute(
                """
                INSERT INTO sprint_sequences (tenant_id, project_key, next_number)
                VALUES (%s, %s, %s)
                ON CONFLICT (tenant_id, project_key) DO NOTHING
                """,
                (tkey, project_key, first_number),
            )
            cur.execute(
                "SELECT next_number FROM sprint_sequences"
                " WHERE tenant_id = %s AND project_key = %s FOR UPDATE",
                (tkey, project_key),
            )
            number = int(cur.fetchone()[0])
            # Recheck with the project lock held: a concurrent attempt may
            # have committed this key while we waited. Return its draft before
            # enforcing the one-pending rule, without consuming a number.
            cur.execute(
                "SELECT sprint_id, tenant_id, project_key FROM sprints WHERE idempotency_key = %s",
                (idempotency_key,),
            )
            existing = cur.fetchone()
            if existing is not None:
                if (existing[1], existing[2]) != (tkey, project_key):
                    raise SprintTransitionError("idempotency key belongs to another sprint scope")
                conn.rollback()
                found = self.get(
                    existing[0] if isinstance(existing[0], UUID) else UUID(str(existing[0]))
                )
                assert found is not None
                return found, False
            cur.execute(
                "SELECT 1 FROM sprints WHERE tenant_id = %s AND project_key = %s AND state = %s",
                (tkey, project_key, PENDING),
            )
            if cur.fetchone() is not None:
                raise SprintTransitionError(
                    f"project {project_key!r} already has a pending sprint; "
                    "exactly one pending is allowed"
                )
            sprint.display_number = number
            cur.execute(
                f"INSERT INTO sprints ({_SPRINT_COLS}, writer_fleet, writer_commit, writer_db)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    str(sprint.sprint_id),
                    tkey,
                    project_key,
                    number,
                    sprint.window_start,
                    sprint.window_end,
                    sprint.cadence,
                    sprint.timezone,
                    sprint.state,
                    json.dumps(sprint.blocked) if sprint.blocked else None,
                    str(sprint.current_revision_id) if sprint.current_revision_id else None,
                    str(sprint.approved_revision_id) if sprint.approved_revision_id else None,
                    sprint.decision_id,
                    sprint.closed_at,
                    sprint.close_reason,
                    sprint.report_id,
                    sprint.kpi_verdict,
                    idempotency_key,
                    json.dumps(sprint.payload),
                    sprint.created_at,
                    sprint.updated_at,
                    stamp["writer_fleet"],
                    stamp["writer_commit"],
                    stamp["writer_db"],
                ),
            )
            cur.execute(
                "INSERT INTO sprint_revisions (revision_id, sprint_id, revision_no, plan, risk)"
                " VALUES (%s,%s,%s,%s,%s)",
                (
                    str(revision.revision_id),
                    str(sprint.sprint_id),
                    revision.revision_no,
                    json.dumps(revision.plan),
                    revision.risk,
                ),
            )
            cur.execute(
                "UPDATE sprint_sequences SET next_number = %s, updated_at = NOW()"
                " WHERE tenant_id = %s AND project_key = %s",
                (number + 1, tkey, project_key),
            )
            self._insert_transition(cur, receipt, stamp)
            conn.commit()
        return sprint, True

    def seed_sequence(self, tenant_id: str | None, project_key: str, next_number: int) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sprint_sequences (tenant_id, project_key, next_number)
                VALUES (%s, %s, %s)
                ON CONFLICT (tenant_id, project_key)
                DO UPDATE SET next_number = EXCLUDED.next_number, updated_at = NOW()
                """,
                (tenant_key(tenant_id), project_key, next_number),
            )
            conn.commit()

    def get(self, sprint_id: UUID) -> Sprint | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_SPRINT_COLS} FROM sprints WHERE sprint_id = %s",
                (str(sprint_id),),
            )
            row = cur.fetchone()
            if row is None:
                return None
            cols = [c.strip() for c in _SPRINT_COLS.split(",")]
            return _sprint_from_row(dict(zip(cols, row, strict=True)))

    def get_by_idempotency_key(self, key: str) -> Sprint | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT sprint_id FROM sprints WHERE idempotency_key = %s", (key,))
            row = cur.fetchone()
        if row is None:
            return None
        return self.get(row[0] if isinstance(row[0], UUID) else UUID(str(row[0])))

    def list_for_project(self, tenant_id: str | None, project_key: str) -> list[Sprint]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_SPRINT_COLS} FROM sprints"
                " WHERE tenant_id = %s AND project_key = %s ORDER BY display_number",
                (tenant_key(tenant_id), project_key),
            )
            rows = cur.fetchall()
            cols = [c.strip() for c in _SPRINT_COLS.split(",")]
        return [_sprint_from_row(dict(zip(cols, r, strict=True))) for r in rows]

    def persist_transition(
        self,
        sprint: Sprint,
        receipt: SprintTransition,
        *,
        expected_at: datetime | None,
        revisions: tuple[SprintRevision, ...] = (),
    ) -> datetime:
        stamp = writer_payload(backend="postgres")
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE sprints SET state = %s, blocked = %s,
                    current_revision_id = %s, approved_revision_id = %s,
                    decision_id = %s, closed_at = %s, close_reason = %s,
                    report_id = %s, kpi_verdict = %s, payload = %s,
                    window_start = %s, window_end = %s,
                    writer_fleet = %s, writer_commit = %s, writer_db = %s,
                    updated_at = GREATEST(clock_timestamp(), updated_at + INTERVAL '1 microsecond')
                WHERE sprint_id = %s AND tenant_id = %s AND project_key = %s
                  AND updated_at IS NOT DISTINCT FROM %s::timestamptz
                RETURNING updated_at
                """,
                (
                    sprint.state,
                    json.dumps(sprint.blocked) if sprint.blocked else None,
                    str(sprint.current_revision_id) if sprint.current_revision_id else None,
                    str(sprint.approved_revision_id) if sprint.approved_revision_id else None,
                    sprint.decision_id,
                    sprint.closed_at,
                    sprint.close_reason,
                    sprint.report_id,
                    sprint.kpi_verdict,
                    json.dumps(sprint.payload),
                    sprint.window_start,
                    sprint.window_end,
                    stamp["writer_fleet"],
                    stamp["writer_commit"],
                    stamp["writer_db"],
                    str(sprint.sprint_id),
                    tenant_key(sprint.tenant_id),
                    sprint.project_key,
                    expected_at,
                ),
            )
            row = cur.fetchone()
            if row is None:
                raise SprintTransitionError("sprint changed since read; reload before retrying")
            for revision in revisions:
                self._write_revision(cur, revision)
            self._insert_transition(cur, receipt, stamp)
            conn.commit()
            return row[0]

    @staticmethod
    def _write_revision(cur: Any, revision: SprintRevision) -> None:
        cur.execute(
            """
            INSERT INTO sprint_revisions (revision_id, sprint_id, revision_no, plan, risk, superseded_at)
            VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT (revision_id) DO UPDATE SET superseded_at = EXCLUDED.superseded_at
            """,
            (
                str(revision.revision_id),
                str(revision.sprint_id),
                revision.revision_no,
                json.dumps(revision.plan),
                revision.risk,
                revision.superseded_at,
            ),
        )

    def get_revision(self, revision_id: UUID) -> SprintRevision | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT revision_id, sprint_id, revision_no, plan, risk, superseded_at, created_at"
                " FROM sprint_revisions WHERE revision_id = %s",
                (str(revision_id),),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return SprintRevision(
            revision_id=row[0] if isinstance(row[0], UUID) else UUID(str(row[0])),
            sprint_id=row[1] if isinstance(row[1], UUID) else UUID(str(row[1])),
            revision_no=int(row[2]),
            plan=row[3] if isinstance(row[3], dict) else {},
            risk=row[4],
            superseded_at=_ts(row[5]),
            created_at=_ts(row[6]),
        )

    def list_revisions(self, sprint_id: UUID) -> list[SprintRevision]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT revision_id FROM sprint_revisions WHERE sprint_id = %s ORDER BY revision_no",
                (str(sprint_id),),
            )
            ids = [r[0] for r in cur.fetchall()]
        out = []
        for rid in ids:
            rev = self.get_revision(rid if isinstance(rid, UUID) else UUID(str(rid)))
            if rev is not None:
                out.append(rev)
        return out

    @staticmethod
    def _insert_transition(cur: Any, receipt: SprintTransition, stamp: dict[str, Any]) -> None:
        cur.execute(
            """
            INSERT INTO sprint_transitions
                (transition_id, sprint_id, transition, from_state, to_state,
                 reason, payload, writer_fleet, writer_commit, writer_db)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                str(receipt.transition_id),
                str(receipt.sprint_id) if receipt.sprint_id.int != 0 else None,
                receipt.transition,
                receipt.from_state,
                receipt.to_state,
                receipt.reason,
                json.dumps(receipt.payload),
                stamp["writer_fleet"],
                stamp["writer_commit"],
                stamp["writer_db"],
            ),
        )

    def append_transition(self, receipt: SprintTransition) -> None:
        stamp = writer_payload(backend="postgres")
        with connect() as conn, conn.cursor() as cur:
            self._insert_transition(cur, receipt, stamp)
            conn.commit()

    def list_transitions(self, sprint_id: UUID) -> list[SprintTransition]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT transition_id, transition, from_state, to_state, reason, payload, created_at"
                " FROM sprint_transitions WHERE sprint_id = %s ORDER BY created_at",
                (str(sprint_id),),
            )
            rows = cur.fetchall()
        return [
            SprintTransition(
                transition_id=r[0] if isinstance(r[0], UUID) else UUID(str(r[0])),
                sprint_id=sprint_id,
                transition=str(r[1]),
                from_state=r[2],
                to_state=str(r[3]),
                reason=r[4],
                payload=r[5] if isinstance(r[5], dict) else {},
                created_at=_ts(r[6]),
            )
            for r in rows
        ]
