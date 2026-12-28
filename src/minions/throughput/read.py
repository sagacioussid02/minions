"""Read stage receipts for one tenant (#751 item 1). Read-only.

Postgres only: the receipts (runs, run events, merges, deployments) live in
the database. Every query runs under the tenant's scope, so RLS limits it to
that tenant, and every query also names the tenant explicitly.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from minions.throughput.stages import (
    DecisionTimes,
    DeployTimes,
    MergeTimes,
    RunEvent,
    RunTimes,
)

#: Decision types an engineer executes. Charters, dossier merges and other
#: approvals never get an engineer run, so they would only add "unknown".
EXECUTABLE_TYPES: tuple[str, ...] = ("feature", "bug", "other")


def _j(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def read_receipts(
    tenant_id: str, *, since: datetime, project: str | None = None
) -> dict[str, list[Any]]:
    """Decisions approved since ``since`` and every receipt that follows them."""
    from minions.db.connection import connect, tenant_scope

    proj_sql = " AND project = %s" if project else ""
    proj_arg: tuple[Any, ...] = (project,) if project else ()
    with tenant_scope(tenant_id), connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, project, status, created_at, resolved_at, type FROM decisions "
            "WHERE tenant_id = %s AND resolved_at >= %s AND type = ANY(%s)" + proj_sql,
            (tenant_id, since, list(EXECUTABLE_TYPES), *proj_arg),
        )
        decisions = [
            DecisionTimes(str(r[0]), r[1], str(r[2]), r[3], r[4], str(r[5])) for r in cur.fetchall()
        ]
        ids = [d.decision_id for d in decisions]
        if not ids:
            return {"decisions": [], "runs": [], "merges": [], "deploys": []}
        cur.execute(
            "SELECT r.id, r.subject->>'decision_id', r.state, r.started_at, r.finished_at "
            "FROM runs r WHERE r.tenant_id = %s AND r.kind = 'sprint_task' "
            "AND r.subject->>'decision_id' = ANY(%s)",
            (tenant_id, ids),
        )
        run_rows = cur.fetchall()
        events: dict[str, list[RunEvent]] = {}
        if run_rows:
            cur.execute(
                "SELECT run_id, at, step, status, detail FROM run_events "
                "WHERE tenant_id = %s AND run_id = ANY(%s) ORDER BY at",
                (tenant_id, [r[0] for r in run_rows]),
            )
            for run_id, at, step, status, detail in cur.fetchall():
                d = _j(detail) or {}
                text = str(d.get("text") or "") if isinstance(d, dict) else ""
                events.setdefault(str(run_id), []).append(RunEvent(at, step, status, text))
        runs = [
            RunTimes(str(r[1]), str(r[2]), r[3], r[4], tuple(events.get(str(r[0]), [])))
            for r in run_rows
        ]
        cur.execute(
            "SELECT subject->>'pr_url', state, finished_at FROM runs "
            "WHERE tenant_id = %s AND kind = 'merge' AND created_at >= %s",
            (tenant_id, since),
        )
        merges = [MergeTimes(str(r[0] or ""), str(r[1]), r[2]) for r in cur.fetchall()]
        cur.execute(
            "SELECT project, pr_number, verified_at FROM deployments "
            "WHERE tenant_id = %s AND detected_at >= %s",
            (tenant_id, since),
        )
        deploys = [DeployTimes(r[0], r[1], r[2]) for r in cur.fetchall()]
    return {"decisions": decisions, "runs": runs, "merges": merges, "deploys": deploys}


__all__ = ["EXECUTABLE_TYPES", "read_receipts"]
