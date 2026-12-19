"""Postgres initiative store (migration ``0040_initiative.sql``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from minions.db.connection import connect
from minions.initiative.models import (
    FILED_STATES,
    IN_FLIGHT_STATES,
    OPEN_STATES,
    OUTCOME_STATES,
    Evidence,
    InitiativeError,
    InitiativeItem,
    InitiativePause,
    ItemState,
)
from minions.initiative.store import COOL_OFF_DAYS, is_terminal

_COLUMNS = (
    "id, tenant_id, project, signature, source, kind, tier, score, title, proposer_role, "
    "delegate_role, evidence, state, reason, decision_id, issue_ref, pr_url, created_at, "
    "resolved_at"
)


def _row(r: tuple[Any, ...]) -> InitiativeItem:
    return InitiativeItem(
        id=r[0], tenant_id=str(r[1]), project=r[2], signature=r[3], source=r[4], kind=r[5],
        tier=r[6], score=float(r[7]), title=r[8], proposer_role=r[9], delegate_role=r[10],
        evidence=[Evidence.model_validate(e) for e in (r[11] or [])], state=r[12],
        reason=r[13], decision_id=r[14], issue_ref=r[15], pr_url=r[16], created_at=r[17],
        resolved_at=r[18],
    )  # fmt: skip


class PostgresInitiativeStore:
    def save(self, item: InitiativeItem) -> InitiativeItem:
        with connect() as conn, conn.cursor() as cur:
            try:
                cur.execute(
                    f"INSERT INTO initiative_items ({_COLUMNS}) VALUES "
                    "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        item.id, item.tenant_id, item.project, item.signature, item.source,
                        item.kind, item.tier, item.score, item.title, item.proposer_role,
                        item.delegate_role,
                        Jsonb([e.model_dump(mode="json") for e in item.evidence]),
                        item.state, item.reason, item.decision_id, item.issue_ref, item.pr_url,
                        item.created_at, item.resolved_at,
                    ),
                )  # fmt: skip
            except psycopg.errors.UniqueViolation as e:
                raise InitiativeError(
                    f"an open item already holds signature {item.signature}"
                ) from e
        return item

    def get(self, item_id: UUID) -> InitiativeItem | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM initiative_items WHERE id = %s", (item_id,))
            row = cur.fetchone()
        return _row(row) if row else None

    def update(
        self,
        item_id: UUID,
        *,
        state: ItemState,
        reason: str | None = None,
        pr_url: str | None = None,
        decision_id: str | None = None,
        issue_ref: str | None = None,
        now: datetime | None = None,
    ) -> InitiativeItem | None:
        resolved = (now or datetime.now(UTC)) if is_terminal(state) else None
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE initiative_items SET state = %s, "
                "reason = COALESCE(%s, reason), pr_url = COALESCE(%s, pr_url), "
                "decision_id = COALESCE(%s, decision_id), issue_ref = COALESCE(%s, issue_ref), "
                "resolved_at = COALESCE(%s, resolved_at) "
                f"WHERE id = %s RETURNING {_COLUMNS}",
                (state, reason, pr_url, decision_id, issue_ref, resolved, item_id),
            )
            row = cur.fetchone()
        return _row(row) if row else None

    def list_for_project(
        self, tenant_id: str, project: str, limit: int = 50
    ) -> list[InitiativeItem]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM initiative_items "
                "WHERE tenant_id = %s AND project = %s ORDER BY created_at DESC LIMIT %s",
                (tenant_id, project, limit),
            )
            rows = cur.fetchall()
        return [_row(r) for r in rows]

    def open_signatures(self, tenant_id: str, project: str) -> set[str]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT signature FROM initiative_items "
                "WHERE tenant_id = %s AND project = %s AND state = ANY(%s)",
                (tenant_id, project, list(OPEN_STATES)),
            )
            return {r[0] for r in cur.fetchall()}

    def cooled_signatures(
        self, tenant_id: str, project: str, now: datetime | None = None
    ) -> set[str]:
        cutoff = (now or datetime.now(UTC)) - timedelta(days=COOL_OFF_DAYS)
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT signature FROM initiative_items "
                "WHERE tenant_id = %s AND project = %s AND state = 'closed_by_owner' "
                "AND resolved_at > %s",
                (tenant_id, project, cutoff),
            )
            return {r[0] for r in cur.fetchall()}

    def count_in_flight(self, tenant_id: str, project: str) -> int:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM initiative_items "
                "WHERE tenant_id = %s AND project = %s AND state = ANY(%s)",
                (tenant_id, project, list(IN_FLIGHT_STATES)),
            )
            row = cur.fetchone()
        return int(row[0]) if row else 0

    def count_filed_since(self, tenant_id: str, since: datetime, project: str | None = None) -> int:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM initiative_items "
                "WHERE tenant_id = %s AND (%s::text IS NULL OR project = %s) "
                "AND state = ANY(%s) AND created_at >= %s",
                (tenant_id, project, project, list(FILED_STATES), since),
            )
            row = cur.fetchone()
        return int(row[0]) if row else 0

    def recent_outcomes(
        self, tenant_id: str, project: str, limit: int = 10
    ) -> list[InitiativeItem]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM initiative_items "
                "WHERE tenant_id = %s AND project = %s AND state = ANY(%s) "
                "AND resolved_at IS NOT NULL ORDER BY resolved_at DESC LIMIT %s",
                (tenant_id, project, list(OUTCOME_STATES), limit),
            )
            rows = cur.fetchall()
        return [_row(r) for r in rows]

    def pause(self, pause: InitiativePause) -> InitiativePause:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO initiative_pauses (tenant_id, project, reason, paused_at) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, project) "
                "DO UPDATE SET reason = EXCLUDED.reason, paused_at = EXCLUDED.paused_at",
                (pause.tenant_id, pause.project, pause.reason, pause.paused_at),
            )
        return pause

    def resume(self, tenant_id: str, project: str) -> bool:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM initiative_pauses WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            return bool(cur.rowcount)

    def paused(self, tenant_id: str, project: str) -> InitiativePause | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project, reason, paused_at FROM initiative_pauses "
                "WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return InitiativePause(
            tenant_id=str(row[0]), project=row[1], reason=row[2], paused_at=row[3]
        )
