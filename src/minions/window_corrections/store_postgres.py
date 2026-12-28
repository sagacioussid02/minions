"""Postgres window correction store (migration ``0062_sprint_window_corrections.sql``)."""

from __future__ import annotations

import json
from typing import Any

from minions.db.connection import connect
from minions.window_corrections.store import WindowCorrection

_COLS = (
    "id, tenant_id, project, decision_id, sprint_number, rules_version, reason, "
    "original_start, original_end, corrected_start, corrected_end, original, corrected, "
    "applied_by, created_at"
)


def _json(v: Any) -> Any:
    return v if not isinstance(v, str) else json.loads(v)


def _row(r: Any) -> WindowCorrection:
    return WindowCorrection(
        id=str(r[0]), tenant_id=str(r[1]), project=r[2], decision_id=str(r[3]),
        sprint_number=r[4], rules_version=r[5], reason=r[6], original_start=r[7],
        original_end=r[8], corrected_start=r[9], corrected_end=r[10],
        original=_json(r[11]) or {}, corrected=_json(r[12]) or {}, applied_by=r[13],
        created_at=r[14],
    )  # fmt: skip


class PostgresWindowCorrectionStore:
    def insert(self, correction: WindowCorrection) -> WindowCorrection:
        c = correction
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO sprint_window_corrections ({_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s) "
                "ON CONFLICT (id) DO NOTHING",
                (
                    c.id, c.tenant_id, c.project, c.decision_id, c.sprint_number,
                    c.rules_version, c.reason, c.original_start, c.original_end,
                    c.corrected_start, c.corrected_end, json.dumps(c.original, default=str),
                    json.dumps(c.corrected, default=str), c.applied_by, c.created_at,
                ),
            )  # fmt: skip
            inserted = cur.rowcount == 1
        if inserted:
            return correction
        existing = [r for r in self.for_decision(c.tenant_id, c.decision_id) if r.id == c.id]
        return existing[0] if existing else correction

    def for_decision(self, tenant_id: str, decision_id: str) -> list[WindowCorrection]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM sprint_window_corrections "
                "WHERE tenant_id = %s AND decision_id = %s ORDER BY created_at",
                (tenant_id, decision_id),
            )
            return [_row(r) for r in cur.fetchall()]

    def list_all(self) -> list[WindowCorrection]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLS} FROM sprint_window_corrections ORDER BY created_at")
            return [_row(r) for r in cur.fetchall()]
