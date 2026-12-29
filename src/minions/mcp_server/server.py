"""The MCP server: four read-only tools for one workspace.

Transport is stdio. The workspace is the tenant in ``MINIONS_MCP_TENANT_ID``
(or ``MINIONS_FOUNDER_TENANT_ID``); the database is the usual
``MINIONS_DATABASE_URL``. Every tool only reads.
"""

from __future__ import annotations

import os
from typing import Any

from minions.mcp_server import queries as q


def tenant_from_env() -> str:
    tid = (
        os.environ.get("MINIONS_MCP_TENANT_ID") or os.environ.get("MINIONS_FOUNDER_TENANT_ID") or ""
    ).strip()
    if not tid:
        raise RuntimeError("Set MINIONS_MCP_TENANT_ID to the workspace id this server reads.")
    return tid


def _view(tenant_id: str, fn: Any) -> dict[str, Any]:
    from minions.db.connection import connect, tenant_scope

    with tenant_scope(tenant_id), connect() as conn, conn.cursor() as cur:
        out: dict[str, Any] = fn(cur)
        return out


def crew_overview_data(cur: Any, tenant_id: str) -> dict[str, Any]:
    names = q.project_names(cur, tenant_id)
    projects = []
    for slug, name in names:
        sprint = q.sprint_row(cur, tenant_id, (slug, name))
        projects.append(
            {
                "project": name,
                "sprint": None
                if sprint is None
                else f"Sprint {sprint['number']} ({sprint['state']})",
                "paused": q.is_paused(cur, tenant_id, name),
                "last_activity": q.last_activity(cur, tenant_id, name),
            }
        )
    return {"project_count": len(projects), "projects": projects}


def project_status_data(cur: Any, tenant_id: str, project: str | None) -> dict[str, Any]:
    out = []
    for slug, name in q.resolve(q.project_names(cur, tenant_id), project):
        keys = (slug, name)
        sprint = q.sprint_row(cur, tenant_id, keys)
        tasks = q.task_counts(cur, tenant_id, keys)
        out.append(
            {
                "project": name,
                "paused": q.is_paused(cur, tenant_id, name),
                "sprint": None
                if sprint is None
                else {k: sprint[k] for k in ("number", "state", "window_end", "blocked")},
                "tasks": tasks,
                "open_questions_for_you": q.open_questions(cur, tenant_id, name),
                "last_activity": q.last_activity(cur, tenant_id, name),
            }
        )
    return {"projects": out}


def sprint_goals_data(cur: Any, tenant_id: str, project: str | None) -> dict[str, Any]:
    out = []
    for slug, name in q.resolve(q.project_names(cur, tenant_id), project):
        sprint = q.sprint_row(cur, tenant_id, (slug, name))
        out.append({"project": name, "sprint": sprint})
    return {"projects": out}


def changes_since_onboarding_data(cur: Any, tenant_id: str, project: str | None) -> dict[str, Any]:
    out = []
    for slug, name in q.resolve(q.project_names(cur, tenant_id), project):
        keys = (slug, name)
        out.append(
            {
                "project": name,
                "at_onboarding": q.baseline(cur, tenant_id, keys),
                "merged_prs_since": q.merged_prs(cur, tenant_id, keys),
                "what_changed": q.changes(cur, tenant_id, keys),
            }
        )
    return {"projects": out}


def build_server(tenant_id: str | None = None) -> Any:
    from mcp.server.mcpserver import MCPServer

    tid = tenant_id or tenant_from_env()
    mcp = MCPServer("minions")

    @mcp.tool()
    def crew_overview() -> dict[str, Any]:
        """How many projects the crew is working on, with each one's current sprint and last activity."""
        return _view(tid, lambda cur: crew_overview_data(cur, tid))

    @mcp.tool()
    def project_status(project: str | None = None) -> dict[str, Any]:
        """Status of one project (name or slug) or all: sprint state, task counts, questions waiting on you, pause."""
        return _view(tid, lambda cur: project_status_data(cur, tid, project))

    @mcp.tool()
    def sprint_goals(project: str | None = None) -> dict[str, Any]:
        """The current sprint's goal and plan items for one project or all."""
        return _view(tid, lambda cur: sprint_goals_data(cur, tid, project))

    @mcp.tool()
    def changes_since_onboarding(project: str | None = None) -> dict[str, Any]:
        """What the repo looked like when Minions started, and what the crew has changed since (merged PRs, summary points)."""
        return _view(tid, lambda cur: changes_since_onboarding_data(cur, tid, project))

    return mcp
