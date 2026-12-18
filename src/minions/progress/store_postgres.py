"""Postgres summary store (migration ``0045_project_direction.sql``)."""

from __future__ import annotations

import json
from typing import Any

from minions.db.connection import connect
from minions.progress.model import ProgressSummary, SummaryPoint


def _dump(points: list[SummaryPoint]) -> str:
    return json.dumps([p.model_dump() for p in points])


def _points(raw: Any) -> list[SummaryPoint]:
    data = raw if isinstance(raw, list) else json.loads(raw or "[]")
    return [SummaryPoint.model_validate(p) for p in data]


class PostgresSummaryStore:
    def get(self, tenant_id: str, project: str) -> ProgressSummary | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project, generated_at, through_merged_at, functional, "
                "non_functional, writer, cost_usd FROM project_summaries "
                "WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            r = cur.fetchone()
        if r is None:
            return None
        return ProgressSummary(
            tenant_id=str(r[0]),
            project=r[1],
            generated_at=r[2],
            through_merged_at=r[3],
            functional=_points(r[4]),
            non_functional=_points(r[5]),
            writer=r[6],
            cost_usd=float(r[7] or 0),
        )

    def save(self, summary: ProgressSummary) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO project_summaries (tenant_id, project, generated_at, "
                "through_merged_at, functional, non_functional, writer, cost_usd) "
                "VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s) "
                "ON CONFLICT (tenant_id, project) DO UPDATE SET "
                "generated_at = EXCLUDED.generated_at, "
                "through_merged_at = EXCLUDED.through_merged_at, "
                "functional = EXCLUDED.functional, non_functional = EXCLUDED.non_functional, "
                "writer = EXCLUDED.writer, cost_usd = EXCLUDED.cost_usd",
                (
                    summary.tenant_id, summary.project, summary.generated_at,
                    summary.through_merged_at, _dump(summary.functional),
                    _dump(summary.non_functional), summary.writer, summary.cost_usd,
                ),
            )  # fmt: skip
