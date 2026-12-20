"""Shadow wiring for the sprint lifecycle (R8 — wiring + shadow only).

PR 5 (#551) built :class:`~minions.sprints.lifecycle.SprintLifecycle`
as the one canonical sprint writer, but nothing outside
``src/minions/sprints/`` imported it: live planning still bumps the
project-keyed ``sprint_counters`` and every surface re-derives sprint
state its own way (RCA #2, §3c/R8). This module is the *wiring* step
of the cutover, deliberately NOT the cutover itself:

* :func:`record_planning_shadow` mirrors one planning-path sprint
  transition (a draft decision landing, plus its in-policy
  auto-approval when planning itself resolved it) into the lifecycle
  store, in shadow. The legacy path — counter bump, decision store,
  owner approval — remains the live behavior and is never consulted
  or altered by the shadow.
* Every mirrored transition also produces a structured
  :class:`ShadowComparisonRecord`: the legacy derivation
  (:func:`~minions.sprints.shadow.derive_legacy_view` over the
  project's decision rows) next to the canonical view
  (:func:`~minions.sprints.view.project_sprint_view` over the
  lifecycle store), with divergences classified by
  :func:`~minions.sprints.shadow.compare_views`. The caller emits the
  record as an ``sprint_shadow_compared`` activity entry, so an
  operator can read the running comparison in the activity feed /
  ``activity_log`` — the gate §7 shadow comparison, produced live
  instead of as a one-off report.

Shadow failures never fail planning: the caller wraps this in
``suppress``/try, exactly like the other best-effort planning
observers. A wrong shadow is a divergence to read, not an outage.

What this module does NOT do (the separate cutover gate, gate §8):
switch any reader or writer to the lifecycle, seed the lifecycle
sequence from legacy numbers (the backfill in
:mod:`minions.sprints.shadow` does that when the gate opens), or
touch ``sprint_counters``. Because the shadow sequence is unseeded,
its display numbers are expected to diverge from legacy numbers —
that divergence is recorded and classified, never hidden.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from minions.models.decision import Decision
from minions.models.manifest import Manifest
from minions.sprints.lifecycle import SprintLifecycle, SprintStore
from minions.sprints.shadow import (
    Divergence,
    LegacySprintRow,
    compare_views,
    derive_legacy_view,
)
from minions.sprints.view import project_sprint_view

logger = logging.getLogger(__name__)


class _DecisionStoreLike(Protocol):
    def list_all(self) -> list[Decision]: ...

    def get(self, decision_id: Any) -> Decision | None: ...


class _EngineerRunsLike(Protocol):
    def get(self, decision_id: str) -> Any: ...


@dataclass
class ShadowComparisonRecord:
    """One live shadow comparison: legacy vs lifecycle, same inputs.

    ``divergences`` is empty only when the two derivations agree on
    every compared field. ``shadow_number_divergence`` names the
    expected unseeded-sequence gap explicitly so it is never mistaken
    for agreement or for a data defect.
    """

    tenant_id: str | None
    project_key: str
    project: str
    decision_id: str
    transition: str
    shadow_sprint_id: str
    shadow_display_number: int
    shadow_state: str
    shadow_created: bool
    legacy_sprint_number: int | None
    legacy: dict[str, Any] = field(default_factory=dict)
    canonical: dict[str, Any] = field(default_factory=dict)
    divergences: list[dict[str, Any]] = field(default_factory=list)
    recorded_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _status_str(status: Any) -> str:
    value = getattr(status, "value", status)
    return str(value)


def legacy_rows_for_project(store: _DecisionStoreLike, manifest: Manifest) -> list[LegacySprintRow]:
    """The project's legacy sprint rows: its decision rows, numbered
    or not (an unnumbered proposal is itself a legacy divergence the
    comparison must count, so — unlike ``_project_sprints`` — rows
    without a number are kept). Dry-run proposals are excluded, same
    as the planning path's own history reads."""
    try:
        decisions = store.list_all()
    except Exception:  # noqa: BLE001 — shadow reads are best-effort
        logger.warning("shadow: could not list decisions for %s", manifest.name, exc_info=True)
        return []
    return [
        LegacySprintRow(
            decision_id=str(d.id),
            sprint_number=d.sprint_number,
            status=_status_str(d.status),
            created_at=d.created_at,
        )
        for d in decisions
        if d.project == manifest.name
        and d.tenant_id == manifest.tenant_id
        and "[DRY RUN]" not in d.summary
    ]


def record_planning_shadow(
    *,
    sprint_store: SprintStore,
    decision_store: _DecisionStoreLike,
    manifest: Manifest,
    decision: Decision,
    engineer_runs_store: _EngineerRunsLike | None = None,
) -> ShadowComparisonRecord:
    """Mirror a planning-path transition into the lifecycle (shadow)
    and return the structured comparison record for it.

    The mirrored transition is the one the planning path just took:
    a draft decision landing (T1), advanced through T3/T6/T4 in the
    shadow when the decision's stored state already shows planning
    itself resolved it (in-policy auto-approval, or an executed sprint
    re-observed on a later planning run). Idempotent per decision: a
    retried planning job returns the existing shadow sprint instead of
    drafting — or burning — again.
    """
    lifecycle = SprintLifecycle(sprint_store)
    tenant_id = manifest.tenant_id
    project_key = manifest.name

    current = decision
    try:
        stored = decision_store.get(decision.id)
        if stored is not None:
            current = stored
    except Exception:  # noqa: BLE001 — fall back to the in-hand decision
        logger.warning("shadow: could not re-read decision %s", decision.id, exc_info=True)

    key = f"planning-shadow:{tenant_id or 'founder'}:{project_key}:decision:{decision.id}"
    sprint, created = lifecycle.create_draft(
        tenant_id=tenant_id,
        project_key=project_key,
        idempotency_key=key,
        plan={"legacy_decision_id": str(decision.id)},
        decision_id=str(decision.id),
        payload={"shadow": True, "legacy_sprint_number": decision.sprint_number},
    )
    status = _status_str(current.status)
    if sprint.state == "pending" and status in ("approved", "executed"):
        assert sprint.current_revision_id is not None
        lifecycle.approve(
            sprint.sprint_id,
            revision_id=sprint.current_revision_id,
            reason="shadow: planning-path decision approved",
        )
        if status == "executed":
            lifecycle.mark_dispatched(sprint.sprint_id, reason="shadow: legacy sprint executed")
        sprint = lifecycle.store.get(sprint.sprint_id) or sprint
    elif sprint.state == "pending" and status in ("rejected", "timed_out"):
        lifecycle.reject(sprint.sprint_id, reason="shadow: legacy proposal rejected/timed out")
        sprint = lifecycle.store.get(sprint.sprint_id) or sprint

    rows = legacy_rows_for_project(decision_store, manifest)
    dispatched: set[str] = set()
    if engineer_runs_store is not None:
        for row in rows:
            try:
                if engineer_runs_store.get(row.decision_id) is not None:
                    dispatched.add(row.decision_id)
            except Exception:  # noqa: BLE001 — dispatch evidence is best-effort
                continue
    legacy = derive_legacy_view(rows, dispatched_decision_ids=dispatched)
    view = project_sprint_view(sprint_store, tenant_id=tenant_id, project_key=project_key)
    divergences: list[Divergence] = compare_views(legacy, view)
    if decision.sprint_number is not None and sprint.display_number != decision.sprint_number:
        divergences.append(
            Divergence(
                kind="expected-fix",
                field="shadow_display_number",
                detail=(
                    f"shadow sprint for decision {decision.id} carries lifecycle number "
                    f"{sprint.display_number} vs legacy number {decision.sprint_number}: "
                    "the shadow sequence is unseeded — seeding from legacy numbers is "
                    "the cutover gate's backfill step (gate §8), not this wiring"
                ),
            )
        )
    transition = "T1" if created else "replay"
    return ShadowComparisonRecord(
        tenant_id=tenant_id,
        project_key=project_key,
        project=manifest.name,
        decision_id=str(decision.id),
        transition=transition,
        shadow_sprint_id=str(sprint.sprint_id),
        shadow_display_number=sprint.display_number,
        shadow_state=sprint.state,
        shadow_created=created,
        legacy_sprint_number=decision.sprint_number,
        legacy=asdict(legacy),
        canonical={
            "headline_number": view.headline_number,
            "headline_state": view.headline_state,
            "pending_number": view.pending.display_number if view.pending else None,
            "nonterminal_numbers": sorted(s.display_number for s in view.nonterminal),
            "last_closed_number": view.last_closed.display_number if view.last_closed else None,
            "launch_count": view.launch_count,
        },
        divergences=[asdict(d) for d in divergences],
        recorded_at=datetime.now(tz=UTC).isoformat(),
    )


__all__ = [
    "ShadowComparisonRecord",
    "legacy_rows_for_project",
    "record_planning_shadow",
]
