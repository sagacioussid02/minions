"""Tenant execute sweep: runs approved tenant decisions and re-syncs PR state.

Two callers, one code path:

* The web app dispatches it for one tenant the moment that tenant approves
  a decision, so the draft PR appears in minutes.
* An hourly schedule runs it over every tenant (issue #197). A failed
  dispatch used to leave the approval orphaned: the org repo's execute
  sweeps are founder-only, so nothing else would ever pick it up.

Each tenant runs inside its own ``tenant_scope`` and its own try/except, so
one tenant's failure never blocks another's work. CLI helpers are injected,
in keeping with the other ``scheduled/`` modules.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from minions.db.connection import connect, tenant_scope
from minions.db.enforcement import execution_allowed, execution_role
from minions.scheduled.execute_approved import ExecuteApprovedReport


class TenantSweepOutcome(BaseModel):
    tenant_id: str
    report: ExecuteApprovedReport | None = None
    pr_sync_error: str | None = None
    error: str | None = None


class TenantSweepReport(BaseModel):
    outcomes: list[TenantSweepOutcome] = Field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(o.error or (o.report is not None and o.report.errored) for o in self.outcomes)


def list_tenant_projects(tenant_id: str | None = None) -> dict[str, list[str]]:
    """``{tenant_id: [project, ...]}`` from ``tenant_projects``.

    Limited to ``tenant_id`` when given. The founder's projects live on disk,
    not in this table, so the founder never appears here.
    """
    with connect() as conn, conn.cursor() as cur:
        if tenant_id is None:
            cur.execute(
                "SELECT tenant_id, project FROM tenant_projects ORDER BY tenant_id, project"
            )
        else:
            cur.execute(
                "SELECT tenant_id, project FROM tenant_projects WHERE tenant_id = %s "
                "ORDER BY project",
                (tenant_id,),
            )
        rows = cur.fetchall()
    out: dict[str, list[str]] = {}
    for tid, project in rows:
        out.setdefault(str(tid), []).append(str(project))
    return out


def run_tenant_execute_sweep(
    tenant_projects: dict[str, list[str]],
    *,
    execute: Callable[[list[str]], ExecuteApprovedReport],
    sync_prs: Callable[[str], Any] | None = None,
) -> TenantSweepReport:
    """Execute each tenant's approved decisions, then re-sync its PR state.

    ``execute`` receives the tenant's compound manifest keys
    (``"<tenant_id>:<project>"``), the same filter ``run_execute_approved``
    takes for a dispatched run. ``sync_prs`` receives the tenant id; a sync
    failure is recorded but does not fail the sweep, because the next hour
    (or the PR webhook) catches up.
    """
    report = TenantSweepReport()
    fenced = not execution_allowed()
    for tenant_id, projects in tenant_projects.items():
        outcome = TenantSweepOutcome(tenant_id=tenant_id)
        with tenant_scope(tenant_id):
            if fenced:
                # D4 handoff fence (One Source of Truth PR 4): this
                # sweep is a second claimant for tenant work. An
                # enqueue-only process must not execute approved
                # decisions; PR sync (a projection, not a claimant)
                # still runs below. Dark unless a deployment sets
                # MINIONS_EXECUTION_ROLE=enqueue-only at the cutover gate.
                outcome.error = (
                    f"execution fenced: execution_role={execution_role()} "
                    "(enqueue-only processes never execute tenant decisions)"
                )
            else:
                try:
                    outcome.report = execute([f"{tenant_id}:{p}" for p in projects])
                except Exception as e:  # noqa: BLE001 — isolate one tenant's failure
                    outcome.error = f"{type(e).__name__}: {e}"
            if sync_prs is not None:
                try:
                    sync_prs(tenant_id)
                except Exception as e:  # noqa: BLE001
                    outcome.pr_sync_error = f"{type(e).__name__}: {e}"
        report.outcomes.append(outcome)
    return report
