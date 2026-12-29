"""Re-judge a sprint whose close used the wrong window (sprint-window-correction).

Before #725 and #726, a console approval left the decision payload without
``resolved_at``, so the close pass froze the sprint window from the plan's
creation time. Thirteen sprints closed on such a window, some of them hours
before they were approved. Their audit, floor and lead records stand as
written: the close pass's records are immutable, and its finished midpoint
and end visits mean the scheduler never offers them again.

This module never rewrites those records. It works out the window the sprint
should have run in (from the approval time, keeping the frozen length) and
re-judges the sprint on it, from the same facts the close pass uses: the
sprint's tasks, the engineer runs' merge times and the merged PRs' files.
The result is a separate, versioned correction record that sits beside the
originals and names both windows.

Everything here is pure except :func:`gather_correction_prs`, which reads
pull requests (read-only) through the client it is given.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from minions.models.decision import Decision, DecisionStatus
from minions.models.task import Task
from minions.sprint_audit.close_pass import frozen_window
from minions.sprint_audit.floor import (
    FloorResult,
    PrSignals,
    compute_floor,
    work_order_checks_pass,
    work_order_post_merge_failed,
)
from minions.sprint_audit.rules import (
    PlannedTask,
    PrFile,
    SprintPR,
    audit_sprint,
    judge_pr,
)
from minions.sprints.window import SprintWindow

#: The correction's rules version. A later change to how windows are
#: corrected gets a new version and so a new record; never an edit.
RULES_VERSION = "window-from-approval/v1"

#: How far the frozen start may sit from the approval time and still count
#: as the same window. A console approval and the freeze can land a few
#: seconds apart; a window frozen from creation time is minutes to hours off.
DEFAULT_TOLERANCE = timedelta(seconds=60)

REASON = (
    "The close froze this sprint's window from the plan's creation time, "
    "not its approval time (the approval time was missing from the record "
    "before #725 and #726)."
)


@dataclass(frozen=True)
class CorrectionPlan:
    """One sprint whose frozen window does not start at its approval."""

    tenant_id: str
    project: str
    decision_id: str
    sprint_number: int | None
    original: SprintWindow
    corrected: SprintWindow

    @property
    def shift(self) -> timedelta:
        return self.corrected.start - self.original.start

    @property
    def original_ended_before_approval(self) -> bool:
        return self.original.end <= self.corrected.start


def correction_id(tenant_id: object, project: str, decision_id: object, version: str) -> str:
    """The correction record's identity: one per sprint per rules version."""
    key = f"minions:window-correction:{tenant_id}:{project}:{decision_id}:{version}"
    return str(uuid5(NAMESPACE_URL, key))


def correction_job_key(tenant_id: object, project: str, decision_id: object, version: str) -> str:
    """A job dedupe key that can never collide with the close pass's own
    ``…:sprint_close:<decision>:<visit>`` keys, so a corrective visit
    neither reads as one of the original visits nor suppresses them."""
    return f"{tenant_id}:sprint_close_correction:{decision_id}:{version}"


def plan_correction(
    decision: Decision, *, tolerance: timedelta = DEFAULT_TOLERANCE
) -> CorrectionPlan | None:
    """The correction this sprint needs, or None when it needs none.

    A sprint needs one only when it was approved (approved or executed),
    has an approval time, has a frozen window, and that window starts more
    than ``tolerance`` away from the approval time. The corrected window
    starts at the approval time and keeps the frozen window's length (the
    cadence frozen with it), so only the start moves."""
    if decision.status not in (DecisionStatus.APPROVED, DecisionStatus.EXECUTED):
        return None
    approved_at = decision.resolved_at
    if approved_at is None:
        return None
    original = frozen_window(decision)
    if original is None:
        return None
    if abs(original.start - approved_at) <= tolerance:
        return None
    length = original.end - original.start
    return CorrectionPlan(
        tenant_id=str(decision.tenant_id or ""),
        project=decision.project,
        decision_id=str(decision.id),
        sprint_number=decision.sprint_number,
        original=original,
        corrected=SprintWindow(start=approved_at, end=approved_at + length),
    )


def plan_corrections(
    decisions: Iterable[Decision],
    *,
    closed: Callable[[Decision], bool],
    tolerance: timedelta = DEFAULT_TOLERANCE,
) -> list[CorrectionPlan]:
    """Every closed sprint that needs a correction, oldest window first.

    ``closed`` says whether the sprint already has its terminal close
    record. An open sprint is not corrected: its close has not been
    judged yet, and it now closes on the approval-time window by itself."""
    out: list[CorrectionPlan] = []
    for d in decisions:
        plan = plan_correction(d, tolerance=tolerance)
        if plan is not None and closed(d):
            out.append(plan)
    out.sort(key=lambda p: (p.original.start, p.project, p.decision_id))
    return out


@dataclass(frozen=True)
class CorrectionPr:
    """One sprint PR as the correction judged it."""

    number: int
    task_id: str | None
    merged: bool
    merged_at: datetime | None
    in_original_window: bool | None
    in_corrected_window: bool | None
    files: tuple[PrFile, ...] = ()
    # Repair A round 5: the head and merge commit from the same PR read.
    head_sha: str | None = None
    merge_commit_sha: str | None = None


@dataclass
class CorrectedClose:
    """The re-judged close: what the sprint delivered on its corrected window."""

    plan: CorrectionPlan
    prs: list[dict[str, Any]]
    audit_verdict: str
    audit_reasons: list[dict[str, Any]]
    floor: FloorResult
    checks_unread: list[int] = field(default_factory=list)
    merge_time_unknown: list[int] = field(default_factory=list)

    def summary(self) -> str:
        p = self.plan
        lines = [
            f"{p.project} Sprint {p.sprint_number}: window moved {_hours(p.shift)} later "
            f"({p.original.start.isoformat()} → {p.corrected.start.isoformat()}).",
            f"Corrected audit: {self.audit_verdict}. Corrected floor: {self.floor.verdict} "
            f"({self.floor.basis_count} of {self.floor.target} on the {self.floor.basis} basis).",
        ]
        if self.checks_unread:
            lines.append(
                "Merged in the corrected window but with no recorded work-order check "
                f"result, so not counted: {', '.join(f'#{n}' for n in self.checks_unread)}."
            )
        if self.merge_time_unknown:
            lines.append(
                "Merged with no recorded merge time, so not counted: "
                f"{', '.join(f'#{n}' for n in self.merge_time_unknown)}."
            )
        return " ".join(lines)


def _hours(delta: timedelta) -> str:
    hours = delta.total_seconds() / 3600
    return f"{hours:.1f}h"


def _inside(window: SprintWindow, at: datetime | None) -> bool | None:
    if at is None:
        return None
    return window.start <= at < window.end


def gather_correction_prs(
    plan: CorrectionPlan,
    tasks: Sequence[Task],
    merged_at_for: Callable[[Task], datetime | None],
    gh: Any,
) -> list[CorrectionPr]:
    """Each task's PR with its merge time and, when merged, its files.

    Read-only: one ``get_pull_request`` per PR and one file listing per
    merged PR. A PR counts as merged in a window only by its recorded
    merge time; GitHub's merged flag without a time leaves the window
    question unknown."""
    numbers: dict[int, Task] = {}
    for t in tasks:
        if t.pr_number is not None:
            numbers.setdefault(t.pr_number, t)
    out: list[CorrectionPr] = []
    for n, task in sorted(numbers.items()):
        pr_read = gh.get_pull_request(n)
        merged = bool(pr_read.merged)
        at = merged_at_for(task) if merged else None
        files: tuple[PrFile, ...] = ()
        if merged:
            files = tuple(
                PrFile(
                    str(f.get("filename", "")),
                    int(f.get("additions", 0) or 0),
                    int(f.get("deletions", 0) or 0),
                    f.get("patch"),
                )
                for f in gh.list_pull_request_files(n, per_page=100)
            )
        out.append(
            CorrectionPr(
                number=n,
                task_id=str(task.id),
                merged=merged,
                merged_at=at,
                in_original_window=_inside(plan.original, at) if merged else False,
                in_corrected_window=_inside(plan.corrected, at) if merged else False,
                files=files,
                head_sha=getattr(pr_read, "head_sha", None),
                merge_commit_sha=getattr(pr_read, "merge_commit_sha", None) if merged else None,
            )
        )
    return out


def rejudge(
    plan: CorrectionPlan,
    *,
    tasks: Sequence[Task],
    prs: Sequence[CorrectionPr],
    runs_by_task: Mapping[str, Any],
    questions: Sequence[Any],
    is_first_sprint: bool,
    crew_merging: bool | None,
) -> CorrectedClose:
    """Re-judge the sprint on its corrected window.

    A PR counts as delivered only when it merged inside the corrected
    window by its recorded merge time. The audit and the floor then run
    exactly as the close pass runs them, over that set, so the corrected
    verdicts differ from the originals only by the window. The floor's
    own rules still apply: a merged PR whose work-order check result was
    never recorded does not count, and is named in ``checks_unread``."""
    by_id = {str(t.id): t for t in tasks}
    sprint_prs: list[SprintPR] = []
    signals: dict[int, PrSignals] = {}
    rows: list[dict[str, Any]] = []
    checks_unread: list[int] = []
    unknown_time: list[int] = []
    for pr in prs:
        delivered = pr.merged and pr.in_corrected_window is True
        if pr.merged and pr.merged_at is None:
            unknown_time.append(pr.number)
        task = by_id.get(pr.task_id or "")
        run = runs_by_task.get(pr.task_id or "")
        checks = work_order_checks_pass(task, run, live_head=pr.head_sha)
        sprint_pr = SprintPR(pr.number, delivered, pr.files if delivered else (), pr.task_id)
        sprint_prs.append(sprint_pr)
        signals[pr.number] = PrSignals(
            verdict=None,
            checks_pass=checks,
            ask_delivered=False,
            post_merge_failed=work_order_post_merge_failed(
                run, task, live_merge=pr.merge_commit_sha
            ),
        )
        fact = judge_pr(sprint_pr, task.category if task is not None else None)
        if delivered and fact.meaningful and checks is None:
            checks_unread.append(pr.number)
        rows.append(
            {
                "pr_number": pr.number,
                "task_id": pr.task_id,
                "merged": pr.merged,
                "merged_at": pr.merged_at.isoformat() if pr.merged_at else None,
                "merged_at_evidence": "run_record" if pr.merged_at else "unknown",
                "in_original_window": pr.in_original_window,
                "in_corrected_window": pr.in_corrected_window,
                "meaningful": fact.meaningful if delivered else None,
                "classes": list(fact.classes) if delivered else [],
                "lines": fact.lines if delivered else 0,
                "checks_pass": checks,
            }
        )
    planned = [PlannedTask(str(t.id), t.category, t.status) for t in tasks]
    audit = audit_sprint(sprint_prs, planned)
    floor = compute_floor(
        tasks=tasks,
        prs=sprint_prs,
        signals=signals,
        questions=questions,
        decision_id=plan.decision_id,
        is_first_sprint=is_first_sprint,
        crew_merging=crew_merging,
    )
    return CorrectedClose(
        plan=plan,
        prs=rows,
        audit_verdict=audit.verdict,
        audit_reasons=[{"code": r.code, "text": r.text, "prs": list(r.prs)} for r in audit.reasons],
        floor=floor,
        checks_unread=checks_unread,
        merge_time_unknown=unknown_time,
    )


__all__ = [
    "DEFAULT_TOLERANCE",
    "REASON",
    "RULES_VERSION",
    "CorrectedClose",
    "CorrectionPlan",
    "CorrectionPr",
    "correction_id",
    "correction_job_key",
    "gather_correction_prs",
    "plan_correction",
    "plan_corrections",
    "rejudge",
]
