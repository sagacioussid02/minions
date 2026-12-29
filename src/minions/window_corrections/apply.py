"""Build and store one sprint's window correction.

The operator runs this per sprint (``minions audit correct-window``), dry
run by default. It reads the sprint's tasks, engineer runs and pull
requests, re-judges the close on the corrected window
(:mod:`minions.sprint_audit.window_correction`) and, only when asked,
inserts one correction record. It files no question, sends nothing,
re-gates no planning and never writes the close pass's own tables.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from minions.models.decision import Decision, DecisionStatus
from minions.models.task import Task
from minions.sprint_audit.window_correction import (
    REASON,
    RULES_VERSION,
    CorrectedClose,
    CorrectionPlan,
    correction_id,
    gather_correction_prs,
    rejudge,
)
from minions.window_corrections.store import WindowCorrection, WindowCorrectionStoreLike


def is_first_sprint(decision: Decision, decisions: Iterable[Decision]) -> bool:
    """Whether this is the project's first approved sprint, as the floor counts."""
    numbers = [
        d.sprint_number
        for d in decisions
        if d.project == decision.project
        and str(d.tenant_id or "") == str(decision.tenant_id or "")
        and isinstance(d.sprint_number, int)
        and d.status in (DecisionStatus.APPROVED, DecisionStatus.EXECUTED)
    ]
    return bool(numbers) and decision.sprint_number == min(numbers)


def original_summary(audit: Any | None, terminal: Any | None) -> dict[str, Any]:
    """What the original close recorded, for side-by-side display only."""
    out: dict[str, Any] = {}
    if audit is not None:
        out["audit"] = {
            "id": str(getattr(audit, "id", "")),
            "verdict": getattr(audit, "verdict", None),
            "closed_by": getattr(audit, "closed_by", None),
            "rules_version": getattr(audit, "rules_version", None),
        }
    if terminal is not None:
        out["terminal"] = {
            "id": getattr(terminal, "id", None),
            "kind": getattr(terminal, "kind", None),
            "verdict": getattr(terminal, "verdict", None),
            "merged": getattr(terminal, "merged", None),
            "target": getattr(terminal, "target", None),
            "basis": getattr(terminal, "basis", None),
            "cutoff": str(getattr(terminal, "cutoff", "") or ""),
        }
    return out


def crew_merging_from(terminal: Any | None) -> bool | None:
    """The original close's basis decides the corrected one, so the
    correction changes only the window, not the consent reading."""
    basis = getattr(terminal, "basis", None) if terminal is not None else None
    if basis == "merged":
        return True
    if basis == "crew_ready":
        return False
    return None


def build_correction(
    plan: CorrectionPlan,
    *,
    decision: Decision,
    decisions: Sequence[Decision],
    tasks: Sequence[Task],
    runs_by_task: Mapping[str, Any],
    gh: Any,
    questions: Sequence[Any],
    original_audit: Any | None,
    original_terminal: Any | None,
    applied_by: str,
    now: datetime | None = None,
) -> tuple[CorrectedClose, WindowCorrection]:
    """Re-judge the sprint and build (not store) its correction record."""

    def merged_at_for(task: Task) -> datetime | None:
        run = runs_by_task.get(str(task.id))
        at = getattr(run, "merged_at", None) if run is not None else None
        return at if isinstance(at, datetime) else None

    prs = gather_correction_prs(plan, tasks, merged_at_for, gh)
    result = rejudge(
        plan,
        tasks=tasks,
        prs=prs,
        runs_by_task=runs_by_task,
        questions=questions,
        is_first_sprint=is_first_sprint(decision, decisions),
        crew_merging=crew_merging_from(original_terminal),
    )
    f = result.floor
    record = WindowCorrection(
        id=correction_id(plan.tenant_id, plan.project, plan.decision_id, RULES_VERSION),
        tenant_id=plan.tenant_id,
        project=plan.project,
        decision_id=plan.decision_id,
        sprint_number=plan.sprint_number,
        rules_version=RULES_VERSION,
        reason=REASON,
        original_start=plan.original.start,
        original_end=plan.original.end,
        corrected_start=plan.corrected.start,
        corrected_end=plan.corrected.end,
        original=original_summary(original_audit, original_terminal),
        corrected={
            "label": "corrected",
            "audit": {"verdict": result.audit_verdict, "reasons": result.audit_reasons},
            "floor": {
                "verdict": f.verdict,
                "basis": f.basis,
                "merged": f.merged,
                "crew_ready": f.crew_ready,
                "target": f.target,
                "merged_prs": list(f.merged_prs),
                "waiver_reason": f.waiver_reason,
            },
            "prs": result.prs,
            "checks_unread": result.checks_unread,
            "merge_time_unknown": result.merge_time_unknown,
            "summary": result.summary(),
        },
        applied_by=applied_by,
        created_at=now or datetime.now(tz=UTC),
    )
    return result, record


def store_correction(store: WindowCorrectionStoreLike, record: WindowCorrection) -> bool:
    """Insert the record; True when it is new, False when this sprint
    already had a correction under the same rules version (kept as is)."""
    stored = store.insert(record)
    return stored.created_at == record.created_at and stored.id == record.id
