"""The reads behind the MCP tools. Plain functions over a DB-API cursor, so a
test can hand them a fake. Every query filters on ``tenant_id``; the server
also opens its connection inside ``tenant_scope`` so row-level security agrees.
"""

from __future__ import annotations

import json
from typing import Any

_LIVE_TASK = ("in_progress", "review", "blocked", "queued")


def _json(v: Any) -> Any:
    return v if not isinstance(v, str) else json.loads(v or "null")


def _iso(v: Any) -> str | None:
    return v.isoformat() if hasattr(v, "isoformat") else (None if v is None else str(v))


def project_names(cur: Any, tenant_id: str) -> list[tuple[str, str]]:
    """(slug, display name) for each project the workspace has, by name."""
    cur.execute(
        "SELECT project, COALESCE(manifest_json->>'name', project) "
        "FROM tenant_projects WHERE tenant_id = %s ORDER BY 2",
        (tenant_id,),
    )
    return [(r[0], r[1]) for r in cur.fetchall()]


def resolve(names: list[tuple[str, str]], wanted: str | None) -> list[tuple[str, str]]:
    """All projects, or the one matching ``wanted`` by slug or name (case-blind)."""
    if not wanted:
        return names
    w = wanted.strip().lower()
    return [n for n in names if w in (n[0].lower(), n[1].lower())]


def sprint_row(cur: Any, tenant_id: str, keys: tuple[str, str]) -> dict[str, Any] | None:
    """The headline sprint: running, else approved, else pending, else the last closed."""
    cur.execute(
        "SELECT s.display_number, s.state, s.window_start, s.window_end, s.blocked, "
        "       r.plan "
        "FROM sprints s LEFT JOIN sprint_revisions r ON r.revision_id = s.current_revision_id "
        "WHERE s.tenant_id = %s AND s.project_key = ANY(%s) "
        "ORDER BY CASE s.state WHEN 'running' THEN 0 WHEN 'approved_not_dispatched' THEN 1 "
        "  WHEN 'pending' THEN 2 WHEN 'completed' THEN 3 ELSE 4 END, s.display_number DESC "
        "LIMIT 1",
        (tenant_id, list(keys)),
    )
    r = cur.fetchone()
    if r is None or r[1] in ("rejected", "superseded"):
        return None
    plan = _json(r[5]) or {}
    return {
        "number": r[0],
        "state": r[1],
        "window_start": _iso(r[2]),
        "window_end": _iso(r[3]),
        "blocked": _json(r[4]),
        "goal": plan.get("goal") if isinstance(plan, dict) else None,
        "items": plan_items(plan),
    }


def plan_items(plan: Any) -> list[str]:
    """Titles of the plan's items, wherever its sections keep them."""
    out: list[str] = []
    if isinstance(plan, dict):
        for v in plan.values():
            if isinstance(v, list):
                out += [str(i["title"]) for i in v if isinstance(i, dict) and i.get("title")]
    return out[:20]


def task_counts(cur: Any, tenant_id: str, keys: tuple[str, str]) -> dict[str, int]:
    cur.execute(
        "SELECT status, count(*)::int FROM tasks "
        "WHERE tenant_id = %s AND project = ANY(%s) AND status = ANY(%s) GROUP BY status",
        (tenant_id, list(keys), list(_LIVE_TASK) + ["done"]),
    )
    return {r[0]: r[1] for r in cur.fetchall()}


def last_activity(cur: Any, tenant_id: str, name: str) -> str | None:
    cur.execute(
        "SELECT max(ts) FROM activity_log WHERE tenant_id = %s AND project = %s",
        (tenant_id, name),
    )
    r = cur.fetchone()
    return _iso(r[0]) if r else None


def open_questions(cur: Any, tenant_id: str, name: str) -> int:
    cur.execute(
        "SELECT count(*)::int FROM questions WHERE tenant_id = %s "
        "AND payload->>'project' = %s AND status IN ('open', 'escalated', 'asked')",
        (tenant_id, name),
    )
    return int(cur.fetchone()[0])


def is_paused(cur: Any, tenant_id: str, name: str) -> bool:
    cur.execute(
        "SELECT 1 FROM initiative_pauses WHERE tenant_id = %s AND project = %s",
        (tenant_id, name),
    )
    return cur.fetchone() is not None


def baseline(cur: Any, tenant_id: str, keys: tuple[str, str]) -> dict[str, Any] | None:
    cur.execute(
        "SELECT captured_at, source, head_sha, facts FROM project_baselines "
        "WHERE tenant_id = %s AND project = ANY(%s) LIMIT 1",
        (tenant_id, list(keys)),
    )
    r = cur.fetchone()
    if r is None:
        return None
    return {"captured_at": _iso(r[0]), "source": r[1], "head_sha": r[2], "facts": _json(r[3])}


def changes(cur: Any, tenant_id: str, keys: tuple[str, str]) -> dict[str, Any] | None:
    cur.execute(
        "SELECT generated_at, through_merged_at, functional, non_functional, writer "
        "FROM project_summaries WHERE tenant_id = %s AND project = ANY(%s) LIMIT 1",
        (tenant_id, list(keys)),
    )
    r = cur.fetchone()
    if r is None:
        return None
    return {
        "generated_at": _iso(r[0]),
        "through_merged_at": _iso(r[1]),
        "functional": _json(r[2]) or [],
        "non_functional": _json(r[3]) or [],
        "written_by": r[4],
    }


def merged_prs(cur: Any, tenant_id: str, keys: tuple[str, str]) -> int:
    cur.execute(
        "SELECT count(*)::int FROM engineer_runs WHERE tenant_id = %s "
        "AND project = ANY(%s) AND pr_state = 'merged'",
        (tenant_id, list(keys)),
    )
    return int(cur.fetchone()[0])
