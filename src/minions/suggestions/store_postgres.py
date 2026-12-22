"""Postgres suggestion pass store (migration ``0057_pe_suggestion_passes.sql``)."""

from __future__ import annotations

from minions.db.connection import connect
from minions.suggestions.model import PassRecord


class PostgresPassStore:
    def last(self, tenant_id: str, project: str) -> PassRecord | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, tenant_id, project, ran_at, outcome, question_id, reason "
                "FROM pe_suggestion_passes WHERE tenant_id = %s AND project = %s "
                "ORDER BY ran_at DESC LIMIT 1",
                (tenant_id, project),
            )
            r = cur.fetchone()
        if not r:
            return None
        return PassRecord(id=r[0], tenant_id=str(r[1]), project=r[2], ran_at=r[3], outcome=r[4],
                          question_id=r[5], reason=r[6])  # fmt: skip

    def add(self, record: PassRecord) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO pe_suggestion_passes "
                "(id, tenant_id, project, ran_at, outcome, question_id, reason) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (str(record.id), record.tenant_id, record.project, record.ran_at, record.outcome,
                 str(record.question_id) if record.question_id else None, record.reason),
            )  # fmt: skip
