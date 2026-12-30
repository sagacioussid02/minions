"""Postgres retro store (migration ``0069_knowledge_retros.sql``)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from minions.db.connection import connect
from minions.retro.model import MAX_RETRIES, Addendum, Retro, RetroScope
from minions.retro.store import check_scope, require_scope

_COLS = (
    "id, tenant_id, project_id, project, generation, decision_id, window_start, "
    "terminal_receipt_id, status, attempts, lines, lessons, drift, inputs, "
    "owner_answer_revision, last_error, created_at, written_at"
)
_A_COLS = (
    "id, retro_id, tenant_id, project_id, source_kind, source_ref, source_revision, lines, "
    "created_at"
)


def _j(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def _retro(r: Any) -> Retro:
    return Retro(
        id=str(r[0]), tenant_id=str(r[1]), project_id=str(r[2]), project=r[3], generation=r[4],
        decision_id=r[5], window_start=r[6], terminal_receipt_id=r[7], status=r[8],
        attempts=r[9], lines=_j(r[10]) or [], lessons=_j(r[11]) or [], drift=_j(r[12]) or {},
        inputs=_j(r[13]) or {}, owner_answer_revision=r[14], last_error=r[15],
        created_at=r[16], written_at=r[17],
    )  # fmt: skip


def _addendum(r: Any) -> Addendum:
    return Addendum(
        id=str(r[0]), retro_id=str(r[1]), tenant_id=str(r[2]), project_id=str(r[3]),
        source_kind=r[4], source_ref=r[5], source_revision=r[6], lines=_j(r[7]) or [],
        created_at=r[8],
    )  # fmt: skip


def _dump(items: Any) -> str:
    return json.dumps([i.model_dump(mode="json") for i in items])


class PostgresRetroStore:
    def _select(self, cur: Any, retro_id: str) -> Retro | None:
        cur.execute(f"SELECT {_COLS} FROM knowledge_retros WHERE id = %s", (retro_id,))
        row = cur.fetchone()
        return _retro(row) if row else None

    def get(self, retro_id: str) -> Retro | None:
        with connect() as conn, conn.cursor() as cur:
            return self._select(cur, retro_id)

    def write(self, retro: Retro) -> Retro:
        check_scope(retro)
        if retro.status != "written":
            raise ValueError("write() stores written retros only")
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO knowledge_retros ({_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, 'written', %s, %s::jsonb, %s::jsonb, "
                "%s::jsonb, %s::jsonb, %s, NULL, %s, %s) "
                "ON CONFLICT (id) DO UPDATE SET status = 'written', lines = EXCLUDED.lines, "
                "lessons = EXCLUDED.lessons, drift = EXCLUDED.drift, inputs = EXCLUDED.inputs, "
                "owner_answer_revision = EXCLUDED.owner_answer_revision, last_error = NULL, "
                "written_at = EXCLUDED.written_at, "
                "terminal_receipt_id = EXCLUDED.terminal_receipt_id "
                f"WHERE knowledge_retros.status = 'pending' RETURNING {_COLS}",
                (
                    retro.id, retro.tenant_id, retro.project_id, retro.project, retro.generation,
                    retro.decision_id, retro.window_start, retro.terminal_receipt_id,
                    retro.attempts, _dump(retro.lines), _dump(retro.lessons),
                    json.dumps(retro.drift, default=str), json.dumps(retro.inputs),
                    retro.owner_answer_revision, retro.created_at, retro.written_at,
                ),
            )  # fmt: skip
            row = cur.fetchone()
            if row is not None:
                conn.commit()
                return _retro(row)
            existing = self._select(cur, retro.id)
        if existing is None:  # pragma: no cover - the conflict row was deleted
            raise RuntimeError("retro vanished during write")
        return existing

    def fail(self, scope: RetroScope, terminal_receipt_id: str, error: str, now: datetime) -> Retro:
        first = "unverified" if MAX_RETRIES < 1 else "pending"
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO knowledge_retros ({_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, 1, '[]'::jsonb, '[]'::jsonb, "
                "'{}'::jsonb, '{}'::jsonb, NULL, %s, %s, NULL) "
                "ON CONFLICT (id) DO UPDATE SET attempts = knowledge_retros.attempts + 1, "
                "status = CASE WHEN knowledge_retros.attempts + 1 > %s "
                "THEN 'unverified' ELSE 'pending' END, last_error = EXCLUDED.last_error "
                f"WHERE knowledge_retros.status = 'pending' RETURNING {_COLS}",
                (
                    scope.retro_id, scope.tenant_id, scope.project_id, scope.project,
                    scope.generation, scope.decision_id, scope.window_start,
                    terminal_receipt_id, first, error[:200], now, MAX_RETRIES,
                ),
            )  # fmt: skip
            row = cur.fetchone()
            if row is not None:
                conn.commit()
                return _retro(row)
            existing = self._select(cur, scope.retro_id)
        if existing is None:  # pragma: no cover
            raise RuntimeError("retro vanished during fail")
        return existing

    def put_addendum(self, addendum: Addendum) -> Addendum | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO knowledge_retro_addenda ({_A_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s) "
                "ON CONFLICT DO NOTHING RETURNING id",
                (
                    addendum.id, addendum.retro_id, addendum.tenant_id, addendum.project_id,
                    addendum.source_kind, addendum.source_ref, addendum.source_revision,
                    _dump(addendum.lines), addendum.created_at,
                ),
            )  # fmt: skip
            row = cur.fetchone()
            conn.commit()
        return addendum if row is not None else None

    def for_scope(self, tenant_id: str, project_id: str, generation: int) -> list[Retro]:
        """Every retro of one tenant, canonical project and generation, any
        status, oldest window first (company-knowledge K-5 closes). Only
        inside that tenant's own scope, so the tenant's RLS applies too."""
        tenant_id = require_scope(tenant_id)
        with connect(snapshot=True) as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM knowledge_retros WHERE tenant_id = %s AND project_id = %s "
                "AND generation = %s ORDER BY window_start, id",
                (tenant_id, project_id, generation),
            )
            return [_retro(r) for r in cur.fetchall()]

    def addenda_for(self, retro_id: str) -> list[Addendum]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_A_COLS} FROM knowledge_retro_addenda WHERE retro_id = %s "
                "ORDER BY created_at, id",
                (retro_id,),
            )
            return [_addendum(r) for r in cur.fetchall()]
