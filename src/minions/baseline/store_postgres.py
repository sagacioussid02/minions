"""Postgres baseline store (migrations ``0045_project_direction.sql`` and
``0063_beta_startup_identity.sql``)."""

from __future__ import annotations

import json
from typing import Any

from minions.baseline.model import BaselineFacts, ProjectBaseline
from minions.db.connection import connect

_COLS = "tenant_id, project, captured_at, source, head_sha, facts, generation, project_id"

# The current generation is the project's own, from tenant_projects; a
# project with no row there (a founder project read from YAML) is at 1.
_CURRENT = (
    "COALESCE((SELECT tp.current_generation FROM tenant_projects tp "
    "WHERE tp.tenant_id = %s AND tp.project = %s), 1)"
)


def _row(r: Any) -> ProjectBaseline:
    facts = r[5] if isinstance(r[5], dict) else json.loads(r[5] or "{}")
    return ProjectBaseline(
        tenant_id=str(r[0]),
        project=r[1],
        captured_at=r[2],
        source=r[3],
        head_sha=r[4],
        facts=BaselineFacts.model_validate(facts),
        generation=int(r[6]),
        project_id=str(r[7]) if r[7] is not None else None,
    )


class PostgresBaselineStore:
    def get(
        self, tenant_id: str, project: str, generation: int | None = None
    ) -> ProjectBaseline | None:
        with connect() as conn, conn.cursor() as cur:
            if generation is None:
                cur.execute(
                    f"SELECT {_COLS} FROM project_baselines "
                    f"WHERE tenant_id = %s AND project = %s AND generation = {_CURRENT}",
                    (tenant_id, project, tenant_id, project),
                )
            else:
                cur.execute(
                    f"SELECT {_COLS} FROM project_baselines "
                    "WHERE tenant_id = %s AND project = %s AND generation = %s",
                    (tenant_id, project, generation),
                )
            r = cur.fetchone()
        return _row(r) if r is not None else None

    def save_if_absent(self, baseline: ProjectBaseline, *, conn: Any | None = None) -> bool:
        b = baseline
        params = (
            b.tenant_id, b.project, b.captured_at, b.source, b.head_sha,
            b.facts.model_dump_json(), b.generation, b.project_id,
        )  # fmt: skip
        sql = (
            "INSERT INTO project_baselines "
            "(tenant_id, project, captured_at, source, head_sha, facts, generation, project_id) "
            "VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s) "
            "ON CONFLICT (tenant_id, project, generation) DO NOTHING"
        )
        if conn is not None:
            # Join the caller's transaction: no commit here, errors propagate.
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return bool(cur.rowcount)
        with connect() as own, own.cursor() as cur:
            cur.execute(sql, params)
            return bool(cur.rowcount)
