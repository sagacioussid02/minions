"""Legacy sprint derivation, shadow comparison, and backfill (PR 5 task 2).

The old world has no sprint row: a "sprint" is a decisions row with a
nullable ``sprint_number``, and each surface re-derives "current" its
own way (gate doc, current-state section). This module:

* :func:`derive_legacy_view` — the documented legacy derivation (MAX
  sprint_number per decision-status class) over decision rows, kept so
  old and new can be compared on the same captured inputs.
* :func:`compare_views` — classifies every divergence between the
  legacy derivation and the canonical view as ``expected-fix`` (named
  in the gate §7 list), ``legacy-data-defect`` (quarantine for owner
  review), or ``new-code-bug`` (blocks cutover). Zero unexplained
  divergences is the pass bar.
* :func:`backfill_sprints` — idempotent import of legacy sprints into
  the lifecycle store. Duplicate numbers within a project are
  adjudicated per gate §4.6: earliest ``created_at`` keeps the number,
  later rows are quarantined as ``superseded`` with provenance — never
  silently merged. Unnumbered proposals are reported, not invented a
  number. The backfill is machinery for the cutover stage: it is not
  run automatically anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from minions.sprints.lifecycle import (
    APPROVED,
    COMPLETED,
    PENDING,
    REJECTED,
    RUNNING,
    SprintLifecycle,
    SprintStore,
)
from minions.sprints.view import ProjectSprintView

# Decision status → canonical sprint state for legacy rows. `executed`
# splits on whether any task actually dispatched: without run evidence
# the honest mapping is approved_not_dispatched; the caller passes the
# set of decision ids with engineer runs.
_LEGACY_STATE = {
    "pending": PENDING,
    "approved": APPROVED,
    "rejected": REJECTED,
    "timed_out": REJECTED,
}


@dataclass
class LegacySprintRow:
    decision_id: str
    sprint_number: int | None
    status: str
    created_at: datetime | None = None


@dataclass
class LegacyView:
    headline_number: int | None = None
    headline_state: str = "no_sprint"
    pending_number: int | None = None
    nonterminal_numbers: list[int] = field(default_factory=list)
    last_closed_number: int | None = None
    launch_count: int = 0
    duplicate_numbers: list[int] = field(default_factory=list)
    unnumbered: int = 0


def _legacy_state(status: str, *, dispatched: bool) -> str:
    if status == "executed":
        return RUNNING if dispatched else APPROVED
    return _LEGACY_STATE.get(status, PENDING)


def derive_legacy_view(
    rows: list[LegacySprintRow], *, dispatched_decision_ids: set[str] | None = None
) -> LegacyView:
    """The legacy MAX-based derivation, as the old surfaces compute it."""
    dispatched = dispatched_decision_ids or set()
    numbered = [r for r in rows if r.sprint_number is not None]
    view = LegacyView(unnumbered=len(rows) - len(numbered))
    counts: dict[int, int] = {}
    for r in numbered:
        counts[int(r.sprint_number)] = counts.get(int(r.sprint_number), 0) + 1
    view.duplicate_numbers = sorted(n for n, c in counts.items() if c > 1)

    def state_of(r: LegacySprintRow) -> str:
        return _legacy_state(r.status, dispatched=r.decision_id in dispatched)

    nonterminal = [r for r in numbered if state_of(r) in (PENDING, APPROVED, RUNNING)]
    view.nonterminal_numbers = sorted(int(r.sprint_number) for r in nonterminal)
    pending = [r for r in numbered if state_of(r) == PENDING]
    view.pending_number = max((int(r.sprint_number) for r in pending), default=None)
    closed = [r for r in numbered if r.status == "executed"]
    view.last_closed_number = max((int(r.sprint_number) for r in closed), default=None)
    view.launch_count = sum(1 for r in numbered if r.status in ("approved", "executed"))

    # Legacy headline: MAX over the in-flight classes, the scheduler's
    # rule (approved, or executed with work still open) approximated by
    # the nonterminal set; surfaces differ in detail — that difference
    # is itself one of the divergences this comparison exists to name.
    for state in (RUNNING, APPROVED, PENDING):
        candidates = [int(r.sprint_number) for r in nonterminal if state_of(r) == state]
        if candidates:
            view.headline_number = max(candidates)
            view.headline_state = state
            return view
    if view.last_closed_number is not None:
        view.headline_number = view.last_closed_number
        view.headline_state = COMPLETED
    return view


@dataclass
class Divergence:
    kind: str  # "expected-fix" | "legacy-data-defect" | "new-code-bug"
    field: str
    detail: str


EXPECTED_FIXES = (
    "tenant collision",
    "headline tie-break",
    "payload-fallback removal",
    "audit close-rule change",
)


def compare_views(legacy: LegacyView, new: ProjectSprintView) -> list[Divergence]:
    """Classify divergences between the legacy derivation and the
    canonical view for one project, on the same captured inputs."""
    out: list[Divergence] = []
    if legacy.duplicate_numbers:
        out.append(
            Divergence(
                kind="legacy-data-defect",
                field="display_number",
                detail=(
                    f"duplicate sprint numbers in legacy data: {legacy.duplicate_numbers} "
                    "(tenant-less counter collision or re-bump); quarantined per gate §4.6"
                ),
            )
        )
    if legacy.unnumbered:
        out.append(
            Divergence(
                kind="legacy-data-defect",
                field="display_number",
                detail=(
                    f"{legacy.unnumbered} unnumbered proposal(s) in legacy data "
                    "(bump failure was non-fatal); they carry no sprint identity"
                ),
            )
        )
    new_numbers = sorted(s.display_number for s in new.nonterminal)
    if legacy.nonterminal_numbers != new_numbers:
        out.append(
            Divergence(
                kind="expected-fix",
                field="nonterminal_set",
                detail=(
                    f"nonterminal sets differ (headline tie-break): "
                    f"legacy {legacy.nonterminal_numbers} vs canonical {new_numbers}"
                ),
            )
        )
    if legacy.headline_number != new.headline_number:
        out.append(
            Divergence(
                kind="expected-fix",
                field="headline",
                detail=(
                    f"headline differs (headline tie-break): legacy "
                    f"#{legacy.headline_number} ({legacy.headline_state}) vs canonical "
                    f"#{new.headline_number} ({new.headline_state})"
                ),
            )
        )
    if legacy.launch_count != new.launch_count:
        out.append(
            Divergence(
                kind="new-code-bug",
                field="launch_count",
                detail=(
                    f"launch count differs with no named expected fix: legacy "
                    f"{legacy.launch_count} vs canonical {new.launch_count} — blocks cutover"
                ),
            )
        )
    return out


@dataclass
class BackfillReport:
    created: int = 0
    skipped_existing: int = 0
    quarantined: list[dict[str, Any]] = field(default_factory=list)
    unnumbered: list[str] = field(default_factory=list)


def backfill_sprints(
    lifecycle: SprintLifecycle,
    *,
    tenant_id: str | None,
    project_key: str,
    rows: list[LegacySprintRow],
    dispatched_decision_ids: set[str] | None = None,
    completed_decision_ids: set[str] | None = None,
) -> BackfillReport:
    """Idempotently import legacy decision-based sprints.

    Each legacy row becomes a sprint keyed by an idempotency key naming
    its decision, so a re-run creates nothing twice. Numbers are
    preserved exactly (existing projects keep their numbers, D2): the
    sequence is seeded to each row's legacy number just before its
    creation, and left above the legacy maximum at the end.

    Adjudication (gate §4.6): for a duplicated number the earliest
    ``created_at`` row keeps the number and its state; later rows are
    imported under a fresh number and quarantined ``superseded`` with
    provenance — never silently merged. Legacy data holding several
    pending proposals gets the same treatment: the earliest pending
    stays pending, the rest are quarantined. An ``executed`` row counts
    as completed only when the caller supplies closure evidence
    (``completed_decision_ids``); otherwise it imports as running (it
    dispatched) or approved-not-dispatched.
    """
    dispatched = dispatched_decision_ids or set()
    completed = completed_decision_ids or set()
    report = BackfillReport()
    numbered = sorted(
        (r for r in rows if r.sprint_number is not None),
        key=lambda r: (int(r.sprint_number), r.created_at or datetime.min),
    )
    report.unnumbered = [r.decision_id for r in rows if r.sprint_number is None]
    if not numbered:
        return report
    store: SprintStore = lifecycle.store
    max_number = max(int(r.sprint_number) for r in numbered)

    def state_of(row: LegacySprintRow) -> str:
        if row.status == "executed" and row.decision_id in completed:
            return COMPLETED
        return _legacy_state(row.status, dispatched=row.decision_id in dispatched)

    # Creation order respects the one-pending contract: non-pending rows
    # first (each leaves pending immediately), then surplus pending rows
    # (created and quarantined), then the keeper pending row last.
    keepers: dict[int, str] = {}
    pending_rows = [r for r in numbered if state_of(r) == PENDING]
    keeper_pending = pending_rows[0] if pending_rows else None
    ordered = [r for r in numbered if state_of(r) != PENDING]
    ordered += [r for r in pending_rows if r is not keeper_pending]
    if keeper_pending is not None:
        ordered.append(keeper_pending)

    for row in ordered:
        key = f"backfill:{tenant_id or 'founder'}:{project_key}:decision:{row.decision_id}"
        if store.get_by_idempotency_key(key) is not None:
            report.skipped_existing += 1
            continue
        number = int(row.sprint_number)
        state = state_of(row)
        duplicate_of = keepers.get(number)
        surplus_pending = state == PENDING and row is not keeper_pending
        quarantine_reason: str | None = None
        if duplicate_of is not None:
            quarantine_reason = "duplicate sprint number in legacy data (gate §4.6)"
            report.quarantined.append(
                {
                    "decision_id": row.decision_id,
                    "sprint_number": number,
                    "kept_decision_id": duplicate_of,
                    "reason": quarantine_reason,
                }
            )
        elif surplus_pending:
            quarantine_reason = "surplus pending proposal in legacy data (gate §4.6)"
            report.quarantined.append(
                {
                    "decision_id": row.decision_id,
                    "sprint_number": number,
                    "reason": quarantine_reason,
                }
            )
        else:
            keepers[number] = row.decision_id
        # Seed so allocation returns the legacy number — or, for a
        # quarantined duplicate, a fresh number above the legacy max
        # (the colliding number stays with the keeper, uniquely).
        store.seed_sequence(tenant_id, project_key, max_number + 1 if quarantine_reason else number)
        sprint, created = lifecycle.create_draft(
            tenant_id=tenant_id,
            project_key=project_key,
            idempotency_key=key,
            plan={"legacy_decision_id": row.decision_id},
            decision_id=row.decision_id,
            payload={
                "backfilled_from_decision": row.decision_id,
                "legacy_status": row.status,
                "legacy_number": number,
            },
        )
        if not created:
            report.skipped_existing += 1
            continue
        assert sprint.current_revision_id is not None
        if quarantine_reason is not None:
            lifecycle.quarantine(sprint.sprint_id, reason=quarantine_reason)
        elif state == PENDING:
            pass
        elif state == APPROVED:
            lifecycle.approve(sprint.sprint_id, revision_id=sprint.current_revision_id)
        elif state == RUNNING:
            lifecycle.approve(sprint.sprint_id, revision_id=sprint.current_revision_id)
            lifecycle.mark_dispatched(sprint.sprint_id, reason="backfill: dispatched")
        elif state == COMPLETED:
            lifecycle.approve(sprint.sprint_id, revision_id=sprint.current_revision_id)
            lifecycle.mark_dispatched(sprint.sprint_id, reason="backfill: dispatched")
            lifecycle.close(
                sprint.sprint_id,
                boundary=True,
                kpi_verdict="unverified",
                reason="backfill: legacy executed sprint with closure evidence",
            )
        elif state == REJECTED:
            lifecycle.reject(sprint.sprint_id, reason="backfill: legacy rejected/timed out")
        report.created += 1
    store.seed_sequence(tenant_id, project_key, max_number + 1)
    return report


__all__ = [
    "BackfillReport",
    "Divergence",
    "EXPECTED_FIXES",
    "LegacySprintRow",
    "LegacyView",
    "backfill_sprints",
    "compare_views",
    "derive_legacy_view",
]
