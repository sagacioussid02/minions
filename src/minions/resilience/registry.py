"""Scoped project lookup for the trusted operator-only observe command.

``load_tenant_manifests`` reads every tenant's rows on an elevated
connection and filters afterwards; the observe command must not. This
reads exactly one ``tenant_projects`` row, by tenant and project, on a
connection opened inside ``tenant_scope`` (the NOBYPASSRLS app role and
the tenant GUC), so RLS applies before anything is read. It refuses to run
outside that tenant's scope.

This is not end-user authentication: ``--tenant`` is trusted because only
an operator runs the CLI. A tenant-facing caller needs an authorized
subject and canonical grants first.
"""

from __future__ import annotations

import json
from typing import Any

from minions.db.connection import active_tenant, connect
from minions.models.manifest import Manifest


class ScopeError(RuntimeError):
    """The lookup was attempted outside the requested tenant's scope."""


def scoped_manifest(tenant_id: str, project: str) -> Manifest | None:
    """The tenant's own manifest for ``project``, or None when it has no
    such project (or the row does not validate). Must run inside
    ``tenant_scope(tenant_id)``."""
    if not tenant_id.strip() or active_tenant() != tenant_id:
        raise ScopeError("the project lookup must run inside the requested tenant's scope")
    from minions.config.portfolio_per_tenant import parse_team

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT tp.tenant_id::text, tp.project, tp.manifest_json, ps.settings->'team' "
            "FROM tenant_projects tp LEFT JOIN project_settings ps "
            "ON ps.tenant_id::text = tp.tenant_id::text "
            "AND ps.project = COALESCE(tp.manifest_json->>'name', tp.project) "
            "WHERE tp.tenant_id::text = %s AND tp.project = %s",
            (tenant_id, project),
        )
        rows = cur.fetchall()
    if len(rows) != 1:
        return None
    tid, name, manifest_json, team = rows[0]
    if str(tid) != tenant_id or name != project:
        return None
    try:
        raw: dict[str, Any] = (
            manifest_json if isinstance(manifest_json, dict) else json.loads(manifest_json)
        )
        raw = {**raw, "tenant_id": tenant_id}
        raw.setdefault("owner", "unknown")
        m = Manifest.model_validate(raw)
        m.crew_team = parse_team(team, f"{tenant_id}:{project}")
    except Exception:  # noqa: BLE001 - an invalid row is no project, never a crash
        return None
    return m
