"""Evaluate already-normalized sprint evidence; never fetch or persist it."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

Status = Literal["met", "missed", "unverified"]
Kind = Literal["feature", "bug", "devops", "infra", "docs"]
KPI_NAMES = ("outcome", "delivery", "quality", "continuity", "cost_reliability", "learning")


@dataclass(frozen=True)
class Scope:
    tenant: str
    project: str
    sprint: str
    start: datetime
    end: datetime
    cutoff: datetime


@dataclass(frozen=True)
class Plan:
    approval_id: str
    scope: Scope
    work: tuple[tuple[str, Kind], ...]
    method: str
    baseline: Decimal
    target: Decimal
    direction: Literal["at_least", "at_most"]
    delivery_ratio: Decimal
    next_draft_within: timedelta
    cap: Decimal
    followup_within: timedelta
    exceptions: tuple[tuple[Kind, str], ...] = ()
    approved_infra: tuple[str, ...] = ()


@dataclass(frozen=True)
class Merge:
    work_id: str
    pr_id: str
    merged_at: datetime
    head: str
    author: str
    review_head: str | None
    reviewer: str | None
    checks_head: str | None
    checks_passed: bool | None  # All required checks, not just any check.
    accepted_head: str | None
    useful: bool | None
    followup_at: datetime | None = None


@dataclass(frozen=True)
class Evidence:
    scope: Scope
    observed_method: str | None = None
    observed_baseline: Decimal | None = None
    observed_outcome: Decimal | None = None
    merges: tuple[Merge, ...] = ()
    merges_complete: bool = False
    unresolved_high_critical: bool | None = None
    next_eligible_at: datetime | None = None
    next_drafts: tuple[tuple[str, datetime], ...] = ()
    manual_kicks: int | None = None
    continuity_complete: bool = False
    actual_spend: Decimal | None = None
    ledger_complete: bool = False
    attributed: bool = False
    duplicate_effects: int | None = None
    applied_change: str | None = None
    recurrence_checked: bool | None = None
    recurrence: bool | None = None


@dataclass(frozen=True)
class Result:
    status: Status
    reason: str


def _result(answer: bool | None, reason: str) -> Result:
    status: Status = "unverified" if answer is None else "met" if answer else "missed"
    return Result(status, reason)


def evaluate(plan: Plan, ev: Evidence) -> dict[str, Result]:
    """No KPI returns met from unknown evidence or a different snapshot."""
    s = plan.scope
    aware = all(t.utcoffset() is not None for t in (s.start, s.end, s.cutoff))
    if (
        not aware
        or not plan.approval_id
        or not all((s.tenant, s.project, s.sprint))
        or not s.start < s.end <= s.cutoff
        or s != ev.scope
    ):
        return dict.fromkeys(KPI_NAMES, _result(None, "scope or approved snapshot missing"))

    outcome = None
    if (
        plan.method
        and ev.observed_method == plan.method
        and ev.observed_baseline == plan.baseline
        and ev.observed_outcome is not None
        and ev.observed_outcome.is_finite()
        and plan.target.is_finite()
        and plan.baseline.is_finite()
    ):
        if plan.direction == "at_least":
            outcome = ev.observed_outcome >= plan.target
        elif plan.direction == "at_most":
            outcome = ev.observed_outcome <= plan.target

    work = dict(plan.work)
    # A PR cannot stand in for several accepted work items; conflicting rows
    # are unverifiable. Identical replays are not additional work.
    rows = {
        m
        for m in ev.merges
        if m.merged_at.utcoffset() is not None and s.start <= m.merged_at < s.end
    }
    by_pr = {m.pr_id: m for m in rows}
    ambiguous = len(by_pr) != len(rows) or any(not m.pr_id for m in rows)
    verified: set[str] = set()
    unknown = any(m.merged_at.utcoffset() is None for m in ev.merges)
    proof_bad = False
    followup_bad = False
    followup_unknown = False
    delivered_kinds: dict[Kind, set[str]] = {}
    for m in rows:
        if m.work_id not in work:
            continue
        if m.useful is False:
            proof_bad = True
            continue
        fields = (m.head, m.author, m.review_head, m.reviewer, m.checks_head, m.accepted_head)
        known_bad = (
            m.checks_passed is False
            or (m.reviewer and m.reviewer == m.author)
            or any(
                h and m.head and h != m.head
                for h in (m.review_head, m.checks_head, m.accepted_head)
            )
        )
        if known_bad:
            proof_bad = True
            continue
        if not all(fields) or m.checks_passed is None or m.useful is None:
            unknown = True
            continue
        verified.add(m.work_id)
        delivered_kinds.setdefault(work[m.work_id], set()).add(m.work_id)
        due = m.merged_at + plan.followup_within
        if (
            m.followup_at is not None
            and m.followup_at.utcoffset() is not None
            and m.merged_at <= m.followup_at <= min(due, s.cutoff)
        ):
            continue
        if s.cutoff >= due and ev.merges_complete:
            followup_bad = True
        else:
            followup_unknown = True
    limits: dict[Kind, tuple[int, int]] = {
        "feature": (1, 2),
        "bug": (2, 3),
        "devops": (1, 1),
        "docs": (1, 1),
    }
    exceptions = {kind for kind, reason in plan.exceptions if reason.strip()}
    checklist = all(
        kind in exceptions or lo <= len(delivered_kinds.get(kind, set())) <= hi
        for kind, (lo, hi) in limits.items()
    )
    checklist = checklist and delivered_kinds.get("infra", set()) <= set(plan.approved_infra)
    complete = ev.merges_complete and not ambiguous
    delivery = None
    if (
        complete
        and not unknown
        and work
        and len(work) == len(plan.work)
        and all(work)
        and plan.delivery_ratio.is_finite()
        and 0 < plan.delivery_ratio <= 1
    ):
        delivery = bool(
            verified
            and Decimal(len(verified)) / len(work) >= plan.delivery_ratio
            and checklist
            and not proof_bad
        )

    quality = None
    if ev.unresolved_high_critical is True or proof_bad or followup_bad:
        quality = False
    elif complete and not unknown and not followup_unknown and ev.unresolved_high_critical is False:
        quality = bool(verified)

    continuity = None
    if ev.manual_kicks is not None and ev.manual_kicks > 0:
        continuity = False
    elif (
        ev.continuity_complete
        and ev.next_eligible_at is not None
        and ev.next_eligible_at.utcoffset() is not None
        and s.start <= ev.next_eligible_at <= s.cutoff
        and ev.manual_kicks == 0
        and plan.next_draft_within > timedelta(0)
        and all(ident and at.utcoffset() is not None for ident, at in ev.next_drafts)
    ):
        drafts = {(ident, at) for ident, at in ev.next_drafts if at <= s.cutoff}
        deadline = ev.next_eligible_at + plan.next_draft_within
        if drafts or deadline <= s.cutoff:
            continuity = len(drafts) == 1 and all(
                ev.next_eligible_at <= at <= deadline for _, at in drafts
            )

    spend_ok = None
    if ev.duplicate_effects is not None and ev.duplicate_effects > 0:
        spend_ok = False
    elif (
        ev.ledger_complete
        and ev.attributed
        and ev.actual_spend is not None
        and ev.actual_spend.is_finite()
        and plan.cap.is_finite()
        and ev.actual_spend >= 0
        and plan.cap >= 0
    ):
        if ev.actual_spend > plan.cap:
            spend_ok = False
        elif ev.duplicate_effects == 0:
            spend_ok = True

    learning = None
    if ev.applied_change and ev.applied_change.strip() and ev.recurrence_checked is True:
        learning = None if ev.recurrence is None else not ev.recurrence

    return {
        "outcome": _result(outcome, "approved method, baseline and target"),
        "delivery": _result(delivery, "accepted useful merges against approved committed work"),
        "quality": _result(
            quality, "exact-head review, checks, acceptance, follow-up and severity"
        ),
        "continuity": _result(continuity, "one eligible draft within threshold and no manual kick"),
        "cost_reliability": _result(
            spend_ok, "reconciled actual cost and external-effect evidence"
        ),
        "learning": _result(learning, "applied next-sprint change and recurrence check"),
    }
