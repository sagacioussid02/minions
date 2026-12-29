"""Read the T-1a records from Postgres in one snapshot (read-only).

Every query runs in one REPEATABLE READ READ ONLY transaction, opened by
``connect(snapshot=True)`` before the tenant scope's role switch, so the read
is a single snapshot with the database's own ``now()`` as ``as_of``. A tenant
read runs inside ``tenant_scope`` (the NOBYPASSRLS app role and row-level
security) and also filters on the tenant; the project filter applies to
every relation. Nothing is written.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from minions.throughput.stages import Deploy, Order, PassClaim, Plan, Report, Run, build_chains


def _j(v: Any) -> dict[str, Any]:
    if isinstance(v, dict):
        return v
    if isinstance(v, str | bytes) and v:
        out = json.loads(v)
        return out if isinstance(out, dict) else {}
    return {}


def _ts(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v)
        except ValueError:
            return None
    return None


def _where(
    tenant: str | None, project: str | None, *, t: str = "tenant_id"
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    args: list[Any] = []
    if tenant is not None:
        clauses.append(f"{t} = %s")
        args.append(tenant)
    if project is not None:
        clauses.append("project = %s")
        args.append(project)
    return (" AND ".join(clauses) or "TRUE"), args


def read_snapshot(cur: Any, *, tenant: str | None, project: str | None, days: int) -> Report:
    """Read on a cursor whose transaction is already the snapshot."""
    cur.execute("SELECT now()")
    as_of: datetime = cur.fetchone()[0]
    since = as_of - timedelta(days=days)
    scope_sql, scope_args = _where(tenant, project)

    cur.execute(
        f"SELECT id::text, tenant_id::text, project, status, resolved_at FROM decisions "
        f"WHERE {scope_sql} AND sprint_number IS NOT NULL AND tenant_id IS NOT NULL "
        "AND created_at >= %s",
        (*scope_args, since),
    )
    plans = [Plan(r[0], r[1], r[2], r[3], r[4]) for r in cur.fetchall()]
    ids = [p.decision_id for p in plans]

    cur.execute(
        f"SELECT id::text, decision_id::text, tenant_id::text, project FROM tasks "
        f"WHERE {scope_sql} AND decision_id::text = ANY(%s)",
        (*scope_args, ids),
    )
    orders = [Order(r[0], r[1], r[2], r[3]) for r in cur.fetchall() if r[2]]

    cur.execute(
        "SELECT decision_id, tenant_id::text, project, completed_at, payload, task_key "
        f"FROM engineer_runs WHERE {scope_sql} AND decision_id = ANY(%s)",
        (*scope_args, ids),
    )
    runs: list[Run] = []
    for decision_id, tid, proj, completed_at, raw, task_key in cur.fetchall():
        p = _j(raw)
        if not tid:
            continue
        runs.append(
            Run(
                decision_id=str(decision_id),
                task_id=p.get("task_id"),
                tenant_id=tid,
                project=proj,
                completed_at=completed_at,
                skipped=bool(p.get("skipped")),
                dry_run=bool(p.get("dry_run")),
                pr_number=p.get("pr_number"),
                pr_state=p.get("pr_state"),
                merged_at=_ts(p.get("merged_at")),
                merge_sha=p.get("merge_sha") or None,
                pr_url=p.get("pr_url"),
                pr_url_unverified=p.get("pr_url_unverified") or None,
                task_key=task_key or "",
                # No row records the repository the order was bound to, so
                # identity stays unproven rather than borrowed from today's
                # manifest.
                bound_repo=None,
            )
        )

    # Passes are counted, never attributed to an order. A tenant-wide pass
    # (project NULL) is included in a project read.
    t_sql, t_args = _where(tenant, None)
    p_sql = "(project = %s OR project IS NULL)" if project is not None else "TRUE"
    p_args = [project] if project is not None else []
    cur.execute(
        f"SELECT tenant_id::text, project, claimed_at FROM jobs WHERE {t_sql} AND {p_sql} "
        "AND kind = 'execute_approved' AND claimed_at IS NOT NULL AND claimed_at >= %s",
        (*t_args, *p_args, since),
    )
    claims = [PassClaim(r[0], r[1], r[2]) for r in cur.fetchall() if r[0]]

    cur.execute(
        f"SELECT tenant_id::text, project, merge_sha, status FROM deployments "
        f"WHERE {scope_sql} AND tenant_id IS NOT NULL",
        tuple(scope_args),
    )
    # The provider's own deploy time is not recorded on these rows, so no
    # release span is measured from them (detected and verified times are
    # observations, never the release time).
    deploys = [Deploy(r[0], r[1], r[2], r[3]) for r in cur.fetchall()]

    cur.execute(
        f"SELECT tenant_id::text, project, manifest_json FROM tenant_projects WHERE {scope_sql}",
        tuple(scope_args),
    )
    # Today's deploy target, shown as context only: it cannot prove whether
    # a historical merge needed a release.
    release: dict[tuple[str, str], str] = {}
    for tid, proj, raw in cur.fetchall():
        m = _j(raw)
        target = (m.get("deploy") or {}).get("target")
        release[(tid, m.get("name") or proj)] = str(target) if target else "unset"

    scope = f"tenant {tenant}" if tenant else "all tenants (operator)"
    if project:
        scope += f", project {project}"
    scope += f", plans created in the last {days} days"
    return build_chains(
        plans=plans,
        orders=orders,
        runs=runs,
        claims=claims,
        deploys=deploys,
        release_by_project=release,
        as_of=as_of,
        scope=scope,
    )


def read(*, tenant: str | None, project: str | None, days: int) -> Report:
    """Open the snapshot. ``tenant=None`` is the operator-only cross-tenant read."""
    from contextlib import nullcontext

    from minions.db.connection import connect, tenant_scope

    scope = tenant_scope(tenant) if tenant else nullcontext()
    with scope, connect(snapshot=True) as conn, conn.cursor() as cur:
        report = read_snapshot(cur, tenant=tenant, project=project, days=days)
        conn.rollback()  # read-only: nothing to keep
    return report
