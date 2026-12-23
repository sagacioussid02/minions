"""Isolated KPI read adapter for PR 5's lifecycle, not a dispatch or close authority."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from minions.sprint_delivery.kpis import KPI_NAMES, Evidence, Plan, Result, Scope, evaluate
from minions.sprint_delivery.policy import reliable_sprint_delivery_enabled
from minions.sprints.lifecycle import APPROVED, COMPLETED, RUNNING, SprintStore

_TARGETS = TypeAdapter(Plan)


def approved_report(
    store: SprintStore,
    *,
    tenant_id: str,
    project_key: str,
    sprint_id: UUID,
    cutoff: datetime,
    evidence: Evidence,
) -> dict[str, Result]:
    """Read the exact approved revision's pilot contract or return unverified.

    No caller-supplied targets, status guesses or lifecycle writes. Live
    invocation needs a consistent canonical read and normalized evidence;
    this stage adapter is not a transactional reservation or an approval check.
    """

    def unknown(reason: str) -> dict[str, Result]:
        return dict.fromkeys(KPI_NAMES, Result("unverified", reason))

    if not reliable_sprint_delivery_enabled(tenant_id):
        return unknown("pilot is disabled for this tenant")
    sprint = store.get(sprint_id)
    if sprint is None or (sprint.tenant_id, sprint.project_key) != (tenant_id, project_key):
        return unknown("sprint is not available for this scope")
    if (
        sprint.state not in (APPROVED, RUNNING, COMPLETED)
        or sprint.approved_revision_id is None
        or sprint.approved_revision_id != sprint.current_revision_id
        or not sprint.decision_id
        or sprint.window_start is None
        or sprint.window_end is None
    ):
        return unknown("approved revision, decision or canonical window missing")
    revision = store.get_revision(sprint.approved_revision_id)
    if revision is None or revision.sprint_id != sprint_id or revision.superseded_at is not None:
        return unknown("approved revision cannot be verified")
    raw = revision.plan.get("sprint_delivery_kpis_v1")
    if not isinstance(raw, dict) or "approval_id" in raw or "scope" in raw:
        return unknown("approved KPI targets are missing or invalid")
    scope = Scope(
        tenant_id, project_key, str(sprint_id), sprint.window_start, sprint.window_end, cutoff
    )
    try:
        plan = _TARGETS.validate_python(
            {
                **raw,
                "approval_id": str(revision.revision_id),
                "scope": scope,
            }
        )
    except ValidationError:
        return unknown("approved KPI targets are missing or invalid")
    fresh = store.get(sprint_id)
    if fresh != sprint:
        return unknown("sprint changed while its approved revision was read")
    return evaluate(plan, evidence)
