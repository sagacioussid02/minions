"""Read the launch report's input rows. SELECT only, operator-wide or per cohort."""

from __future__ import annotations

from typing import Any

from minions.db.connection import connect, unscoped


def load_report_inputs(tenant_ids: list[str] | None, project: str | None) -> dict[str, Any]:
    where = "WHERE (%(t)s::text[] IS NULL OR tenant_id::text = ANY(%(t)s)) "
    where += "AND (%(p)s::text IS NULL OR project = %(p)s)"
    args = {"t": tenant_ids, "p": project}

    def q(sql: str, cols: list[str]) -> list[dict[str, Any]]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(sql.format(where=where), args)
            return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    with unscoped():
        return {
            "decisions": q(
                "SELECT id::text, project, status, sprint_number FROM decisions {where}",
                ["id", "project", "status", "sprint_number"],
            ),
            "costs": q(
                "SELECT project, decision_id, role, cost_usd FROM cost_log {where}",
                ["project", "decision_id", "role", "cost_usd"],
            ),
            "runs": q(
                "SELECT project, decision_id, pr_url, payload FROM engineer_runs {where}",
                ["project", "decision_id", "pr_url", "payload"],
            ),
            "job_events": q(
                "SELECT project, event, payload FROM activity_log {where} "
                "AND event IN ('job_succeeded','job_retrying','job_dead')",
                ["project", "event", "payload"],
            ),
            "items": q(
                "SELECT project, decision_id, kind, source, state FROM initiative_items {where}",
                ["project", "decision_id", "kind", "source", "state"],
            ),
        }
