"""Postgres sprint audit store (migration ``0048_phase1.sql``)."""

from __future__ import annotations

import json
from typing import Any

from minions.db.connection import connect
from minions.sprint_audit.rules import RULES_VERSION
from minions.sprint_audit.store import StoredAudit

_COLS = (
    "id, tenant_id, project, decision_id, sprint_number, verdict, reasons, prs, "
    "closed_by, rules_version, created_at"
)


def _json(v: Any) -> Any:
    return v if not isinstance(v, str) else json.loads(v)


def _row(r: Any) -> StoredAudit:
    return StoredAudit(
        id=r[0], tenant_id=str(r[1]), project=r[2], decision_id=r[3], sprint_number=r[4],
        verdict=r[5], reasons=_json(r[6]), prs=_json(r[7]), closed_by=r[8],
        rules_version=r[9], created_at=r[10],
    )  # fmt: skip


class PostgresSprintAuditStore:
    def insert(self, audit: StoredAudit) -> StoredAudit:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO sprint_audits ({_COLS}) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s) "
                "ON CONFLICT ON CONSTRAINT sprint_audits_one_per_rules DO NOTHING",
                (
                    str(audit.id), audit.tenant_id, audit.project, audit.decision_id,
                    audit.sprint_number, audit.verdict, json.dumps(audit.reasons),
                    json.dumps(audit.prs), audit.closed_by, audit.rules_version,
                    audit.created_at,
                ),
            )  # fmt: skip
            inserted = cur.rowcount == 1
        if inserted:
            return audit
        existing = self.for_decision(audit.tenant_id, audit.decision_id, audit.rules_version)
        return existing or audit

    def for_decision(
        self, tenant_id: str, decision_id: str, rules_version: str = RULES_VERSION
    ) -> StoredAudit | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM sprint_audits "
                "WHERE tenant_id = %s AND decision_id = %s AND rules_version = %s",
                (tenant_id, decision_id, rules_version),
            )
            r = cur.fetchone()
        return _row(r) if r else None

    def latest(self, tenant_id: str, project: str) -> StoredAudit | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM sprint_audits WHERE tenant_id = %s AND project = %s "
                "ORDER BY created_at DESC LIMIT 1",
                (tenant_id, project),
            )
            r = cur.fetchone()
        return _row(r) if r else None
