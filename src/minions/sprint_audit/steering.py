"""In-window steering (crew-lead-loop task 3, design D3).

The floor sweep already visits in-window sprints and computes their
counts. This pass rides those visits: when the window is past its
midpoint and the basis count (``crew_ready``, or ``merged`` when the
floor basis is ``merged``) is under half the target, the PO tries to
append ONE smaller steering order while steering can still work —
the same information the floor evaluates at close, acted on at
midpoint instead.

Actions, in order (D3):

1. Blocked orders keep the #645 replan path — unchanged, caps
   unchanged. A sprint short because an order is blocked is NOT
   steered; the pass records a declined decision naming the replan
   path and leaves the blocked order to ``crews/replan.py``.
2. Short for non-blocked reasons: the PO may append one steering
   order drawn from the project's owner goals or backlog (supplied
   by the caller through ``candidates_for`` — the same sources the
   planner draws from: the saved settings' owner intent and the
   profile's open issues). The candidate must pass the full plan-time
   gate set (``plan_grounding.grounding_violations`` — symbol,
   executability, completeness) and fit the remaining window budget.
   Candidates are tried in order; the first that passes both is
   appended through the same PlanItem → refinement → Task path a
   planned item takes (``create_task``), so it carries the work-order
   stamp (#663) and can actually dispatch. It is stamped
   ``payload["steering"]`` so the lead record derives the decision
   and later sweeps see the cap as spent.
3. No action available (no candidate, every candidate gate-failing
   or over budget, no profile to gate against): the PO records a
   below-floor-trend exception on the lead record, visible
   immediately. Steering NEVER files an owner question mid-window —
   this module takes no question writer at all; the close keeps its
   existing ``floor_waiver`` ask if the sprint lands short.

Caps: at most one steering addition per sprint, enforced across
sweeps from the decision's ``steering`` counter AND the sprint's
tasks (any task carrying the ``steering`` stamp), whichever records
more — the replan counters' pattern. The replan caps are separate
and untouched.

The steering decision — taken or declined, with reason — is recorded
either way the trigger fires, as structured lead-record decisions
(D1/D18) emitted through ``record_decision``; the recorder
(``lead.append_decision_entry`` in the sweep wiring) dedupes by
identity, so repeated sweeps re-recording the same decline write
nothing twice. A capped or untriggered visit records nothing.

**Remaining-window budget.** No effort→hours table exists elsewhere
in the codebase, so this module owns one (:data:`EFFORT_HOURS`): a
candidate fits when its effort's hours fit in the time left before
the window ends. Deterministic, like the rest of the sweep: no LLM
call is made anywhere in this pass.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from minions.crews.plan_grounding import (
    PlanFacts,
    RefLookup,
    SymbolLookup,
    grounding_violations,
)
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.task import Task, TaskCategory
    from minions.onboarding.profile import ProjectProfile
    from minions.sprint_audit.floor import FloorResult
    from minions.sprints.window import SprintWindow

logger = logging.getLogger(__name__)

MAX_STEERING_PER_SPRINT = 1
STEERING_KEY = "steering"

# The remaining-window budget: how many window hours one order of
# each effort size needs to land. Owned here (see module docstring).
EFFORT_HOURS: dict[str, float] = {"xs": 4, "s": 8, "m": 16, "l": 32, "xl": 64}

_SECTION_FOR: dict[str, str] = {
    "feature": "features",
    "bug": "bugs",
    "tech_debt": "tech_debt",
    "ops": "ops",
    "docs": "docs",
}

SteeringStatus = Literal[
    "steered",
    "declined",
    "blocked",
    "capped",
    "not_triggered",
    "window_closed",
]


@dataclass(frozen=True)
class SteeringCandidate:
    """One candidate steering order, drawn from owner goals/backlog.

    ``source`` is ``"owner_goal"`` or ``"backlog"``; ``source_ref``
    names the goal text or backlog item it was drawn from, and is
    stamped on the appended task so the lead record can name it."""

    item: PlanItem
    category: TaskCategory = "feature"
    source: str = "backlog"
    source_ref: str = ""


@dataclass(frozen=True)
class SteeringOutcome:
    decision_id: str
    project: str
    status: SteeringStatus
    task_id: str | None = None
    reason: str | None = None


# ---- trigger math ---------------------------------------------------------------


def past_midpoint(window: SprintWindow, now: datetime) -> bool:
    """The window is at or past its midpoint (and not yet ended)."""
    midpoint = window.start + (window.end - window.start) / 2
    return window.start <= now and midpoint <= now < window.end


def steering_trigger(floor: FloorResult, window: SprintWindow | None, now: datetime) -> bool:
    """D3's trigger: window past midpoint AND basis count under half
    the target. Pro-rated by construction: a one-order first sprint
    (target 1) triggers on a zero count at midpoint, since 0 < 1/2."""
    if window is None or not past_midpoint(window, now):
        return False
    return floor.basis_count * 2 < floor.target


def fits_remaining_window(item: PlanItem, window: SprintWindow, now: datetime) -> bool:
    """The candidate's effort fits in the window time remaining."""
    remaining_hours = (window.end - now).total_seconds() / 3600
    return EFFORT_HOURS.get(item.estimated_effort, 16) <= remaining_hours


# ---- the per-sprint cap -----------------------------------------------------------


def steering_state(decision: Decision) -> dict[str, Any]:
    """The decision's steering counter: ``{"total": n}``, stored in
    the decision's extra fields like the replan counters. Anything
    malformed reads as no steering yet."""
    extra = getattr(decision, "__pydantic_extra__", None) or {}
    raw = extra.get(STEERING_KEY)
    if not isinstance(raw, dict):
        return {"total": 0}
    try:
        return {"total": int(raw.get("total") or 0)}
    except (TypeError, ValueError):
        return {"total": 0}


def _set_steering_state(decision: Decision, state: dict[str, Any]) -> None:
    extra = getattr(decision, "__pydantic_extra__", None) or {}
    decision.__pydantic_extra__ = {**extra, STEERING_KEY: state}


def steering_count(decision: Decision, tasks: Sequence[Task]) -> int:
    """Steering additions this sprint, from the decision counter and
    from the tasks themselves, whichever records more — so a decision
    whose counter was never stamped still cannot exceed the cap."""
    marked = sum(1 for t in tasks if t.payload.get("steering"))
    return max(int(steering_state(decision)["total"]), marked)


# ---- one attempt -------------------------------------------------------------------


def _candidate_plan(candidate: SteeringCandidate) -> StructuredSprintPlan:
    """The one-item plan the gate set judges the candidate against."""
    section = _SECTION_FOR.get(candidate.category, "features")
    return StructuredSprintPlan(
        goal="Steer the sprint toward its delivery floor",
        **{section: [candidate.item]},  # type: ignore[arg-type]
    )


def _emit(record_decision: Callable[[Any], Any] | None, event: Any) -> None:
    if record_decision is None:
        return
    try:
        record_decision(event)
    except Exception:  # noqa: BLE001 - the lead record never blocks steering
        logger.warning("lead decision record failed for steering", exc_info=True)


def _decline(
    *,
    decision: Decision,
    floor: FloorResult,
    base: dict[str, str],
    reason: str,
    record_decision: Callable[[Any], Any] | None,
    exception: bool,
) -> SteeringOutcome:
    """Record a declined steering decision — and, when no action was
    available, the below-floor-trend exception — then report it."""
    from minions.sprint_audit.lead import (
        lead_decision_for_steering_declined,
        lead_decision_for_trend_exception,
    )

    _emit(record_decision, lead_decision_for_steering_declined(reason=reason))
    if exception:
        _emit(
            record_decision,
            lead_decision_for_trend_exception(
                reason=reason,
                basis=floor.basis,
                basis_count=floor.basis_count,
                target=floor.target,
            ),
        )
    return SteeringOutcome(status="declined", reason=reason, **base)  # type: ignore[arg-type]


def attempt_steering(
    decision: Decision,
    floor: FloorResult,
    tasks: Sequence[Task],
    *,
    window: SprintWindow | None,
    candidates: Sequence[SteeringCandidate] = (),
    profile: ProjectProfile | None = None,
    symbol_lookup: SymbolLookup | None = None,
    ref_lookup: RefLookup | None = None,
    facts: PlanFacts | None = None,
    create_task: Callable[[Decision, PlanItem, TaskCategory], Task],
    save_task: Callable[[Task], Any],
    save_decision: Callable[[Decision], Any],
    record_decision: Callable[[Any], Any] | None = None,
    now: datetime | None = None,
) -> SteeringOutcome:
    """Try to steer one in-window sprint. Never raises on a gate
    failure: the failure is recorded on the lead record (through
    ``record_decision``) and reported in the outcome. Files no owner
    question, ever."""
    now = now or datetime.now(tz=UTC)
    base = {"decision_id": str(decision.id), "project": decision.project}
    if window is None or not window.is_open(now):
        return SteeringOutcome(status="window_closed", **base)  # type: ignore[arg-type]
    if not steering_trigger(floor, window, now):
        return SteeringOutcome(status="not_triggered", **base)  # type: ignore[arg-type]
    if steering_count(decision, tasks) >= MAX_STEERING_PER_SPRINT:
        # The cap is spent: the addition (and its decision) is already
        # on record, so a repeat visit records nothing new.
        return SteeringOutcome(status="capped", **base)  # type: ignore[arg-type]

    blocked = [t for t in tasks if t.status == "blocked" and not t.payload.get("replanned_by")]
    if blocked:
        # D3 action (1): blocked orders keep the #645 replan path.
        # Steering does not compete with it, and the replan IS the
        # action available, so no trend exception is recorded.
        reason = (
            "sprint is short with a blocked order; blocked orders keep "
            "the replan path (#645), which is unchanged"
        )
        from minions.sprint_audit.lead import lead_decision_for_steering_declined

        _emit(record_decision, lead_decision_for_steering_declined(reason=reason))
        return SteeringOutcome(status="blocked", reason=reason, **base)  # type: ignore[arg-type]

    if profile is None:
        return _decline(
            decision=decision,
            floor=floor,
            base=base,
            reason="no project profile could be built, so no steering candidate could be gated",
            record_decision=record_decision,
            exception=True,
        )
    if not candidates:
        return _decline(
            decision=decision,
            floor=floor,
            base=base,
            reason="no steering candidate was drawn from the project's owner goals or backlog",
            record_decision=record_decision,
            exception=True,
        )

    failures: list[str] = []
    for candidate in candidates:
        if not fits_remaining_window(candidate.item, window, now):
            failures.append(
                f'"{candidate.item.title}": effort {candidate.item.estimated_effort} '
                "does not fit the remaining window budget"
            )
            continue
        violations = grounding_violations(
            _candidate_plan(candidate), profile, ref_lookup, facts, symbol_lookup
        )
        if violations:
            failures.append(
                f'"{candidate.item.title}": did not pass the plan-time gates: '
                + "; ".join(str(v) for v in violations)
            )
            continue
        created = create_task(decision, candidate.item, candidate.category)
        created.payload["steering"] = True
        created.payload["steering_source"] = candidate.source
        if candidate.source_ref:
            created.payload["steering_source_ref"] = candidate.source_ref
        save_task(created)
        _set_steering_state(decision, {"total": steering_count(decision, tasks) + 1})
        save_decision(decision)
        from minions.sprint_audit.lead import lead_decision_for_steering

        _emit(
            record_decision,
            lead_decision_for_steering(
                task_id=str(created.id),
                source=candidate.source,
                source_ref=candidate.source_ref,
            ),
        )
        return SteeringOutcome(status="steered", task_id=str(created.id), **base)  # type: ignore[arg-type]

    return _decline(
        decision=decision,
        floor=floor,
        base=base,
        reason="no steering candidate could be appended: " + "; ".join(failures),
        record_decision=record_decision,
        exception=True,
    )


# ---- the sweep pass -------------------------------------------------------------------


def _cached_fact(
    cache: dict[str, Any], key: str, fn: Callable[[Decision], Any], decision: Decision
) -> Any:
    """One lazily-read gate fact per sprint; an unread fact stays None
    (the gates stay inert on unknown, exactly as in the replan pass)."""
    if key not in cache:
        try:
            cache[key] = fn(decision)
        except Exception:  # noqa: BLE001 - unread facts: gates stay inert
            cache[key] = None
    return cache[key]


def evaluate_steering(
    *,
    decisions: Iterable[Decision],
    tasks_for: Callable[[Decision], Sequence[Task]],
    window_for: Callable[[Decision], SprintWindow | None],
    floor_for: Callable[[Decision], FloorResult | None],
    candidates_for: Callable[[Decision], Sequence[SteeringCandidate]],
    profile_for: Callable[[Decision], ProjectProfile | None],
    symbol_lookup_for: Callable[[Decision], SymbolLookup | None] | None = None,
    ref_lookup_for: Callable[[Decision], RefLookup | None] | None = None,
    facts_for: Callable[[Decision], PlanFacts | None] | None = None,
    is_closed: Callable[[Decision, Sequence[Task]], bool] | None = None,
    create_task: Callable[[Decision, PlanItem, TaskCategory], Task],
    save_task: Callable[[Task], Any],
    save_decision: Callable[[Decision], Any],
    record_decision_for: Callable[[Decision], Callable[[Any], Any] | None] | None = None,
    now: datetime | None = None,
) -> list[SteeringOutcome]:
    """Steer every triggered in-window sprint among the newest sprints
    per project (the sprint audit's candidate set), using each sprint's
    floor result AS READ FROM its latest ``sprint_floor`` record — the
    counts are the floor computation's, never recomputed here. Never
    raises: a steering failure must not fail the sweep. Returns the
    outcomes for sprints the trigger fired on (plus capped visits), in
    candidate order."""
    from minions.sprint_audit.close import candidates

    now = now or datetime.now(tz=UTC)
    outcomes: list[SteeringOutcome] = []
    for c in candidates(list(decisions)):
        d = c.decision
        try:
            floor = floor_for(d)
            if floor is None:
                continue  # no floor record yet: steering follows the floor
            tasks = list(tasks_for(d))
            if is_closed is not None and is_closed(d, tasks):
                continue
            window = window_for(d)
            # Cheap pre-check: an untriggered sprint needs no gate
            # facts read and records nothing.
            if not steering_trigger(floor, window, now):
                continue
            cache: dict[str, Any] = {}
            outcome = attempt_steering(
                d,
                floor,
                tasks,
                window=window,
                candidates=_cached_fact(cache, "candidates", candidates_for, d) or (),
                profile=_cached_fact(cache, "profile", profile_for, d),
                symbol_lookup=_cached_fact(cache, "symbols", symbol_lookup_for, d)
                if symbol_lookup_for
                else None,
                ref_lookup=_cached_fact(cache, "refs", ref_lookup_for, d)
                if ref_lookup_for
                else None,
                facts=_cached_fact(cache, "facts", facts_for, d) if facts_for else None,
                create_task=create_task,
                save_task=save_task,
                save_decision=save_decision,
                record_decision=record_decision_for(d) if record_decision_for else None,
                now=now,
            )
            if outcome.status not in ("not_triggered", "window_closed"):
                outcomes.append(outcome)
        except Exception:  # noqa: BLE001 - a steering failure never fails the sweep
            logger.warning("steering pass failed for sprint %s", d.id, exc_info=True)
            continue
    return outcomes


__all__ = [
    "EFFORT_HOURS",
    "MAX_STEERING_PER_SPRINT",
    "STEERING_KEY",
    "SteeringCandidate",
    "SteeringOutcome",
    "attempt_steering",
    "evaluate_steering",
    "fits_remaining_window",
    "past_midpoint",
    "steering_count",
    "steering_state",
    "steering_trigger",
]
