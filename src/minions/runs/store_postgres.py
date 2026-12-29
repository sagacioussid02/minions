"""Postgres run store (migration ``0046_run_records.sql``)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from minions.db.connection import connect
from minions.db.identity import stamp_run
from minions.runs.model import Run, RunEvent

_COLS = (
    "id, tenant_id, project, kind, parent_id, subject, title, actor, state, waiting_on, "
    "failure, attempts, heartbeat_at, created_at, started_at, finished_at, updated_at, "
    "writer_fleet, writer_commit, writer_db"
)


def _json(v: Any) -> Any:
    return v if not isinstance(v, str) else json.loads(v)


def _row(r: tuple[Any, ...]) -> Run:
    return Run.model_validate(
        {
            "id": r[0], "tenant_id": str(r[1]), "project": r[2], "kind": r[3],
            "parent_id": r[4], "subject": _json(r[5]) or {}, "title": r[6], "actor": r[7],
            "state": r[8], "waiting_on": _json(r[9]), "failure": _json(r[10]),
            "attempts": r[11], "heartbeat_at": r[12], "created_at": r[13],
            "started_at": r[14], "finished_at": r[15], "updated_at": r[16],
            "writer_fleet": r[17], "writer_commit": r[18], "writer_db": r[19],
        }
    )  # fmt: skip


def _dump(model: Any) -> str | None:
    return None if model is None else model.model_dump_json()


class PostgresRunStore:
    def save(self, run: Run) -> None:
        # Writer stamps (PR 1, D3): filled once, on first save — the ON
        # CONFLICT update below deliberately leaves them untouched, so a
        # later process updating the run never rewrites who created it.
        stamp_run(run, backend="postgres")
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO runs ({_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s::jsonb, %s::jsonb, "
                "%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (id) DO UPDATE SET "
                "state = EXCLUDED.state, waiting_on = EXCLUDED.waiting_on, "
                "failure = EXCLUDED.failure, attempts = EXCLUDED.attempts, "
                "heartbeat_at = EXCLUDED.heartbeat_at, started_at = EXCLUDED.started_at, "
                "finished_at = EXCLUDED.finished_at, updated_at = EXCLUDED.updated_at, "
                "subject = EXCLUDED.subject, title = EXCLUDED.title "
                "WHERE runs.tenant_id = EXCLUDED.tenant_id",
                (
                    run.id, run.tenant_id, run.project, run.kind, run.parent_id,
                    json.dumps(run.subject), run.title, run.actor, run.state,
                    _dump(run.waiting_on), _dump(run.failure), run.attempts,
                    run.heartbeat_at, run.created_at, run.started_at, run.finished_at,
                    run.updated_at, run.writer_fleet, run.writer_commit, run.writer_db,
                ),
            )  # fmt: skip

    def get(self, tenant_id: str, run_id: UUID) -> Run | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM runs WHERE tenant_id = %s AND id = %s",
                (tenant_id, run_id),
            )
            r = cur.fetchone()
        return _row(r) if r else None

    def add_event(self, event: RunEvent) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO run_events (run_id, tenant_id, at, step, status, detail) "
                "VALUES (%s, %s, %s, %s, %s, %s::jsonb)",
                (
                    event.run_id, event.tenant_id, event.at, event.step, event.status,
                    json.dumps(event.detail),
                ),
            )  # fmt: skip

    def events(self, tenant_id: str, run_id: UUID) -> list[RunEvent]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT run_id, tenant_id, at, step, status, detail FROM run_events "
                "WHERE tenant_id = %s AND run_id = %s ORDER BY at, id",
                (tenant_id, run_id),
            )
            rows = cur.fetchall()
        return [
            RunEvent(
                run_id=r[0], tenant_id=str(r[1]), at=r[2], step=r[3], status=r[4],
                detail=_json(r[5]) or {},
            )
            for r in rows
        ]  # fmt: skip

    def children(self, tenant_id: str, run_id: UUID) -> list[Run]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM runs WHERE tenant_id = %s AND parent_id = %s "
                "ORDER BY created_at",
                (tenant_id, run_id),
            )
            return [_row(r) for r in cur.fetchall()]

    def live(self, tenant_id: str, project: str | None = None) -> list[Run]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM runs WHERE tenant_id = %s "
                "AND state IN ('queued', 'running', 'waiting') "
                "AND (%s::text IS NULL OR project = %s) ORDER BY updated_at DESC LIMIT 200",
                (tenant_id, project, project),
            )
            return [_row(r) for r in cur.fetchall()]
