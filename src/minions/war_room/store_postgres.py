"""Postgres war room store (migration ``0038_war_rooms.sql``)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg

from minions.db.connection import connect
from minions.war_room.models import WarRoom, WarRoomError

_COLUMNS = (
    "id, tenant_id, project, outcome, ends_at, status, declared_by, created_at, "
    "ended_at, end_reason"
)


def _row(r: tuple[Any, ...]) -> WarRoom:
    return WarRoom(
        id=r[0], tenant_id=str(r[1]), project=r[2], outcome=r[3], ends_at=r[4], status=r[5],
        declared_by=r[6], created_at=r[7], ended_at=r[8], end_reason=r[9],
    )  # fmt: skip


# The sweep's reads add migration 0039's bookkeeping columns. Kept apart from
# _COLUMNS so planning's `live` lookup works before 0039 is applied.
_SWEEP_COLUMNS = _COLUMNS + ", last_digest_at, last_replan_at"


def _sweep_row(r: tuple[Any, ...]) -> WarRoom:
    room = _row(r[:10])
    room.last_digest_at, room.last_replan_at = r[10], r[11]
    return room


class PostgresWarRoomStore:
    def live(self, tenant_id: str, now: datetime | None = None) -> WarRoom | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM war_rooms "
                "WHERE tenant_id = %s AND status = 'active' AND ends_at > %s",
                (tenant_id, now or datetime.now(UTC)),
            )
            row = cur.fetchone()
        return _row(row) if row else None

    def declare(self, room: WarRoom) -> WarRoom:
        with connect() as conn, conn.cursor() as cur:
            # An active row past its time box doesn't block a new one: record
            # its end first (D1), in the same transaction.
            cur.execute(
                "UPDATE war_rooms SET status = 'ended', ended_at = ends_at, "
                "end_reason = 'time box ran out' "
                "WHERE tenant_id = %s AND status = 'active' AND ends_at <= %s",
                (room.tenant_id, room.created_at),
            )
            try:
                cur.execute(
                    f"INSERT INTO war_rooms ({_COLUMNS}) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        room.id, room.tenant_id, room.project, room.outcome, room.ends_at,
                        room.status, room.declared_by, room.created_at, room.ended_at,
                        room.end_reason,
                    ),
                )  # fmt: skip
            except psycopg.errors.UniqueViolation as e:
                raise WarRoomError(
                    "a war room is already live; end it before declaring another"
                ) from e
        return room

    def end(self, tenant_id: str, reason: str, now: datetime | None = None) -> WarRoom | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"UPDATE war_rooms SET status = 'ended', ended_at = %s, end_reason = %s "
                f"WHERE tenant_id = %s AND status = 'active' RETURNING {_COLUMNS}",
                (now or datetime.now(UTC), reason, tenant_id),
            )
            row = cur.fetchone()
        return _row(row) if row else None

    def recent(self, tenant_id: str, limit: int = 10) -> list[WarRoom]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM war_rooms WHERE tenant_id = %s "
                "ORDER BY created_at DESC LIMIT %s",
                (tenant_id, limit),
            )
            rows = cur.fetchall()
        return [_row(r) for r in rows]

    def active_all(self) -> list[WarRoom]:
        with connect() as conn, conn.cursor() as cur:
            # Unscoped: the sweep spans tenants.
            cur.execute(f"SELECT {_SWEEP_COLUMNS} FROM war_rooms WHERE status = 'active'")
            rows = cur.fetchall()
        return [_sweep_row(r) for r in rows]

    def end_room(self, room_id: UUID, reason: str, ended_at: datetime) -> WarRoom | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE war_rooms SET status = 'ended', ended_at = %s, end_reason = %s "
                f"WHERE id = %s AND status = 'active' RETURNING {_SWEEP_COLUMNS}",
                (ended_at, reason, room_id),
            )
            row = cur.fetchone()
        return _sweep_row(row) if row else None

    def mark(
        self,
        room_id: UUID,
        *,
        last_digest_at: datetime | None = None,
        last_replan_at: datetime | None = None,
    ) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE war_rooms SET "
                "last_digest_at = COALESCE(%s, last_digest_at), "
                "last_replan_at = COALESCE(%s, last_replan_at) "
                "WHERE id = %s",
                (last_digest_at, last_replan_at, room_id),
            )
