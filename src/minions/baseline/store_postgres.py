"""Postgres baseline store (migration ``0045_project_direction.sql``)."""

from __future__ import annotations

import json

from minions.baseline.model import BaselineFacts, ProjectBaseline
from minions.db.connection import connect


class PostgresBaselineStore:
    def get(self, tenant_id: str, project: str) -> ProjectBaseline | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project, captured_at, source, head_sha, facts "
                "FROM project_baselines WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            r = cur.fetchone()
        if r is None:
            return None
        facts = r[5] if isinstance(r[5], dict) else json.loads(r[5] or "{}")
        return ProjectBaseline(
            tenant_id=str(r[0]),
            project=r[1],
            captured_at=r[2],
            source=r[3],
            head_sha=r[4],
            facts=BaselineFacts.model_validate(facts),
        )

    def save_if_absent(self, baseline: ProjectBaseline) -> bool:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO project_baselines "
                "(tenant_id, project, captured_at, source, head_sha, facts) "
                "VALUES (%s, %s, %s, %s, %s, %s::jsonb) "
                "ON CONFLICT (tenant_id, project) DO NOTHING",
                (
                    baseline.tenant_id, baseline.project, baseline.captured_at,
                    baseline.source, baseline.head_sha, baseline.facts.model_dump_json(),
                ),
            )  # fmt: skip
            return bool(cur.rowcount)
