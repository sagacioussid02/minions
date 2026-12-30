"""Automatic PO replan of blocked orders (delivery-floor-owner-feedback D4).

When a task transitions to ``blocked`` while its sprint's window is still
open, the PO replaces it with ONE smaller order instead of asking the owner
to edit the plan. The replacement is derived deterministically from the
blocked task's own work order (``payload["work_order"]``): the file the
blocked reason names (or, failing that, the last planned file) is dropped,
or — for a single-file order — one added symbol / relied-on symbol is
dropped, and the effort steps down one level. No LLM call is made.
Checks are never dropped directly: a check leaves the order only when
the file or symbol it verifies leaves with it, and a replacement that
would end with zero checks is refused outright (no replacement) — a
checkless order counts as passing elsewhere, so narrowing must never
lower the bar that way. Every replacement is partial by construction:
its title says so (``Replan (partial): …``) and its acceptance criteria
are rewritten to the narrowed scope instead of repeating the original
order's promise.
The narrowed item must pass the full plan-time gate set
(``plan_grounding.grounding_violations``, symbol and executability rules
included) before it is appended as a task on the same decision, through the
same PlanItem → refinement → Task path a planned item takes.

Bookkeeping:

* the original gets ``payload["replanned_by"]`` = the replacement task id
  (a superseded task counts as ended for ``launch/close.is_closable``
  inside its window, and toward neither floor count);
* the replacement gets ``payload["replan_of"]`` = the original task id
  and ``payload["replan_partial"]`` = True, which the sprint_review
  shipped-order listing (``questions/sprint_review.shipped_orders``)
  carries through so the owner sees the order as partial;
* caps live on the decision (its extra fields, the store pattern the
  machinery-attempt counters use): ``replans`` = ``{"total": n,
  "by_order": {task_id: n}}`` — at most one replan per order, two per
  sprint. The counts are also derived from the sprint's tasks (any task
  carrying ``replan_of``), so a decision whose counter was never stamped
  still cannot exceed the caps;
* a failed or capped attempt is recorded once on the task as
  ``payload["replan_attempt"]`` and is never retried by a later sweep.

Trigger point: blocked transitions are set in the engineer runs of
``scheduled/execute_approved`` (and its machinery path). The replan pass
(:func:`evaluate_replans`) runs as a sweep-side pass over the blocked
tasks of in-window sprints in ``execute_approved._audit_sprints`` — the
same wiring shape as ``sprint_audit/floor.evaluate_floors`` — so every
blocked transition a sweep can observe is seen here on a later sweep.
The guardrail owner question ("Edit the plan so…", filed at block time
by ``execute_approved._escalate_blocked_run``) is suppressed while
:func:`replan_available` holds for the blocked task; once the replan is
spent or has failed, normal filing resumes.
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
from minions.models.sprint_plan import (
    PlanItem,
    StructuredSprintPlan,
    WorkCheck,
    render_work_check,
)

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.task import Task, TaskCategory
    from minions.onboarding.profile import ProjectProfile
    from minions.sprints.window import SprintWindow

logger = logging.getLogger(__name__)

MAX_REPLANS_PER_ORDER = 1
MAX_REPLANS_PER_SPRINT = 2
REPLANS_KEY = "replans"
ATTEMPT_KEY = "replan_attempt"

ReplanStatus = Literal[
    "replanned",
    "failed",
    "capped",
    "window_closed",
    "not_blocked",
    "already_superseded",
    "already_attempted",
    "unavailable",
]

_EFFORT_DOWN: dict[str, str] = {"xl": "l", "l": "m", "m": "s", "s": "xs", "xs": "xs"}
_SECTION_FOR: dict[str, str] = {
    "feature": "features",
    "bug": "bugs",
    "tech_debt": "tech_debt",
    "ops": "ops",
    "docs": "docs",
}


@dataclass(frozen=True)
class ReplanOutcome:
    task_id: str
    project: str
    status: ReplanStatus
    replacement_id: str | None = None
    reason: str | None = None


# ---- decision counters -------------------------------------------------------


def replans_state(decision: Decision) -> dict[str, Any]:
    """The decision's replan counters: ``{"total": n, "by_order": {...}}``.

    Stored in the decision's extra fields (its payload slot — the pattern
    the machinery-attempt and sprint-audit counters already use). Anything
    malformed reads as no replans yet."""
    extra = getattr(decision, "__pydantic_extra__", None) or {}
    raw = extra.get(REPLANS_KEY)
    if not isinstance(raw, dict):
        return {"total": 0, "by_order": {}}
    by_order = raw.get("by_order")
    try:
        total = int(raw.get("total") or 0)
    except (TypeError, ValueError):
        total = 0
    return {
        "total": total,
        "by_order": dict(by_order) if isinstance(by_order, dict) else {},
    }


def _set_replans_state(decision: Decision, state: dict[str, Any]) -> None:
    extra = getattr(decision, "__pydantic_extra__", None) or {}
    decision.__pydantic_extra__ = {**extra, REPLANS_KEY: state}


def _order_root_id(task: Task) -> str:
    """The order a task belongs to: a replacement (``replan_of`` set) is
    the same order as its original, so the per-order cap follows the
    lineage — a replacement that blocks does not earn a second replan."""
    return str(task.payload.get("replan_of") or task.id)


def _counts(decision: Decision, tasks: Sequence[Task], task: Task) -> tuple[int, int]:
    """(total replans this sprint, replans of this order), from the decision
    counters and from the tasks themselves, whichever records more."""
    state = replans_state(decision)
    replacements = [t for t in tasks if t.payload.get("replan_of")]
    total = max(int(state["total"]), len(replacements))
    root = _order_root_id(task)
    per_order = max(
        int(state["by_order"].get(root, 0) or 0),
        sum(1 for t in replacements if str(t.payload.get("replan_of")) == root),
        1 if task.payload.get("replan_of") else 0,
    )
    return total, per_order


def replan_available(
    task: Task,
    decision: Decision,
    tasks: Sequence[Task],
    *,
    window_open: bool,
) -> bool:
    """A replan can still replace this blocked order: the task blocked
    inside its sprint's window, it has not been superseded, no replan was
    attempted for it yet, and neither cap is hit. While this holds, the
    "Edit the plan so…" owner question is suppressed for the task."""
    if task.status != "blocked" or not window_open:
        return False
    if task.payload.get("replanned_by") or task.payload.get(ATTEMPT_KEY):
        return False
    total, per_order = _counts(decision, tasks, task)
    return per_order < MAX_REPLANS_PER_ORDER and total < MAX_REPLANS_PER_SPRINT


# ---- the narrowed replacement -------------------------------------------------


def _work_order(task: Task) -> dict[str, Any]:
    order = task.payload.get("work_order")
    return order if isinstance(order, dict) else {}


def _str_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if str(x).strip()]


def _scope_size(files: list[str], symbols: list[str], adds: list[str], checks: list[Any]) -> int:
    return len(files) + len(symbols) + len(adds) + len(checks)


def _check_kind_arg(check: Any) -> tuple[str, str]:
    """A recorded check's (kind, arg), whatever shape it was stored in."""
    if isinstance(check, WorkCheck):
        return check.kind, check.arg
    if isinstance(check, dict):
        return str(check.get("kind") or ""), str(check.get("arg") or "")
    if isinstance(check, str):
        parsed = PlanItem.model_validate({"title": "x", "checks": [check]}).checks
        if parsed:
            return parsed[0].kind, parsed[0].arg
    return "", ""


def _check_references_dropped(
    check: Any, dropped_files: Sequence[str], dropped_symbols: Sequence[str]
) -> bool:
    """Whether a check verifies a dropped file or symbol — the only way
    a check may leave an order. ``file_contains`` verifies its file;
    ``exports`` / ``test_passes`` verify their named symbol/test."""
    kind, arg = _check_kind_arg(check)
    if kind == "file_contains":
        return arg in dropped_files
    if kind in ("exports", "test_passes"):
        return arg in dropped_symbols
    return False


def narrowed_item(task: Task) -> PlanItem | None:
    """The strictly smaller PlanItem derived from the blocked task's work
    order, or None when nothing can be dropped without lowering the bar.

    Deterministic narrowing drops scope, never checks: drop the file
    the blocked reason names when the order has another file to keep
    (else drop the last planned file); for a single-file order drop one
    added symbol, else one relied-on symbol. A check leaves only when
    the file or symbol it verifies was dropped. A replacement that
    would end with zero checks is refused (None): a checkless order
    counts as passing elsewhere, so it would lower the bar to nothing.
    The effort steps down."""
    order = _work_order(task)
    files = _str_list(order.get("files")) or _str_list(task.payload.get("files"))
    if not files:
        return None
    symbols = _str_list(order.get("symbols"))
    adds = _str_list(order.get("adds_symbols"))
    checks: list[Any] = list(order.get("checks") or [])
    before = _scope_size(files, symbols, adds, checks)

    reason = str(
        task.payload.get("blocked_reason") or task.payload.get("merge_blocked_reason") or ""
    )
    dropped_files: list[str] = []
    dropped_symbols: list[str] = []
    if len(files) >= 2:
        named = [f for f in files if f in reason]
        drop = named[-1] if named and len(named) < len(files) else files[-1]
        dropped_files = [drop]
        files = [f for f in files if f != drop]
    elif adds:
        dropped_symbols = [adds[-1]]
        adds = adds[:-1]
    elif symbols:
        dropped_symbols = [symbols[-1]]
        symbols = symbols[:-1]
    else:
        return None
    if dropped_files or dropped_symbols:
        checks = [
            c for c in checks if not _check_references_dropped(c, dropped_files, dropped_symbols)
        ]
    if _scope_size(files, symbols, adds, checks) >= before:
        return None

    parsed_checks: list[WorkCheck] = []
    for c in checks:
        if isinstance(c, WorkCheck):
            parsed_checks.append(c)
        elif isinstance(c, dict):
            parsed = PlanItem.model_validate({"title": "x", "checks": [c]}).checks
            parsed_checks.extend(parsed)
        elif isinstance(c, str):
            parsed_checks.extend(PlanItem.model_validate({"title": "x", "checks": [c]}).checks)
    if not parsed_checks:
        # Narrowing must never produce a checkless order: with no checks
        # left there is nothing left to verify, and a checkless order
        # counts as passing elsewhere.
        return None

    scope_bits: list[str] = []
    if files:
        scope_bits.append("files: " + ", ".join(files))
    if adds:
        scope_bits.append("adds: " + ", ".join(adds))
    if symbols:
        scope_bits.append("relies on: " + ", ".join(symbols))
    criteria = (
        f"Partial replacement for the blocked order '{task.title}': only part "
        "of the original scope remains. "
        + ("Remaining scope — " + "; ".join(scope_bits) + ". " if scope_bits else "")
        + "Done when the remaining checks pass: "
        + ", ".join(render_work_check(c) for c in parsed_checks)
        + "."
    )

    kpi = task.payload.get("kpi")
    wave = task.payload.get("wave")
    return PlanItem(
        title=f"Replan (partial): {task.title}",
        rationale=(
            "A smaller replacement for a blocked sprint order, narrowed to "
            "the part of the original scope that remains possible."
        ),
        acceptance_criteria=criteria,
        estimated_effort=_EFFORT_DOWN.get(task.estimated_effort, "s"),  # type: ignore[arg-type]
        suggested_owner_role=task.owner_role,
        files=files,
        symbols=symbols,
        adds_symbols=adds,
        checks=parsed_checks,
        not_paths=_str_list(order.get("not_paths")),
        not_symbols=_str_list(order.get("not_symbols")),
        kpi=kpi if isinstance(kpi, str) and kpi.strip() else None,
        wave=wave if isinstance(wave, int) and wave >= 1 else None,
    )


def replacement_plan(task: Task, item: PlanItem) -> StructuredSprintPlan:
    """The one-item plan the gate set judges the replacement against."""
    section = _SECTION_FOR.get(task.category, "features")
    return StructuredSprintPlan(
        goal="Replace a blocked sprint order with a smaller one",
        **{section: [item]},  # type: ignore[arg-type]
    )


# ---- one attempt ---------------------------------------------------------------


def _record_attempt(
    task: Task,
    *,
    outcome: str,
    reason: str,
    save_task: Callable[[Task], Any],
    now: datetime,
) -> None:
    task.payload[ATTEMPT_KEY] = {
        "at": now.isoformat(),
        "outcome": outcome,
        "reason": reason[:500],
    }
    save_task(task)


def attempt_replan(
    task: Task,
    decision: Decision,
    tasks: Sequence[Task],
    *,
    window_open: bool,
    profile: ProjectProfile | None,
    symbol_lookup: SymbolLookup | None = None,
    ref_lookup: RefLookup | None = None,
    facts: PlanFacts | None = None,
    create_task: Callable[[Decision, PlanItem, TaskCategory], Task],
    save_task: Callable[[Task], Any],
    save_decision: Callable[[Decision], Any],
    record_decision: Callable[[Any], Any] | None = None,
    now: datetime | None = None,
) -> ReplanOutcome:
    """Try to replace one blocked task. Never raises on a gate failure:
    the failure is recorded on the task and reported in the outcome.

    On a successful replan the deciding path emits its structured
    decision for the sprint's lead record (crew-lead-loop D18) through
    ``record_decision`` when the caller wires one; a recorder failure
    never undoes the replan."""
    now = now or datetime.now(tz=UTC)
    base = {"task_id": str(task.id), "project": task.project}
    if task.status != "blocked":
        return ReplanOutcome(status="not_blocked", **base)  # type: ignore[arg-type]
    if task.payload.get("replanned_by"):
        return ReplanOutcome(status="already_superseded", **base)  # type: ignore[arg-type]
    if task.payload.get(ATTEMPT_KEY):
        return ReplanOutcome(status="already_attempted", **base)  # type: ignore[arg-type]
    if not window_open:
        return ReplanOutcome(status="window_closed", **base)  # type: ignore[arg-type]

    total, per_order = _counts(decision, tasks, task)
    if per_order >= MAX_REPLANS_PER_ORDER:
        reason = "this order already used its one replan"
        _record_attempt(task, outcome="capped", reason=reason, save_task=save_task, now=now)
        return ReplanOutcome(status="capped", reason=reason, **base)  # type: ignore[arg-type]
    if total >= MAX_REPLANS_PER_SPRINT:
        reason = f"this sprint already used its {MAX_REPLANS_PER_SPRINT} replans"
        _record_attempt(task, outcome="capped", reason=reason, save_task=save_task, now=now)
        return ReplanOutcome(status="capped", reason=reason, **base)  # type: ignore[arg-type]

    if profile is None:
        # The gates cannot run without the repo's facts; that is our side
        # being unable to read, not a failed replan — burn no attempt.
        return ReplanOutcome(
            status="unavailable", reason="no project profile could be built", **base
        )  # type: ignore[arg-type]

    item = narrowed_item(task)
    if item is None:
        reason = (
            "no smaller replacement could be derived: the blocked order "
            "records no planned scope that can be narrowed"
        )
        _record_attempt(task, outcome="failed", reason=reason, save_task=save_task, now=now)
        return ReplanOutcome(status="failed", reason=reason, **base)  # type: ignore[arg-type]

    violations = [
        v
        for v in grounding_violations(
            replacement_plan(task, item), profile, ref_lookup, facts, symbol_lookup
        )
        if not v.advisory  # #807 r2: advice never fails a replan
    ]
    if violations:
        reason = "the narrowed replacement did not pass the plan-time gates: " + "; ".join(
            str(v) for v in violations
        )
        _record_attempt(task, outcome="failed", reason=reason, save_task=save_task, now=now)
        return ReplanOutcome(status="failed", reason=reason, **base)  # type: ignore[arg-type]

    replacement = create_task(decision, item, task.category)
    replacement.payload["replan_of"] = str(task.id)
    replacement.payload["replan_partial"] = True
    save_task(replacement)
    task.payload["replanned_by"] = str(replacement.id)
    task.payload[ATTEMPT_KEY] = {
        "at": now.isoformat(),
        "outcome": "replanned",
        "reason": f"replaced by task {replacement.id}",
    }
    save_task(task)
    state = replans_state(decision)
    state["total"] = total + 1
    by_order = dict(state["by_order"])
    by_order[_order_root_id(task)] = per_order + 1
    state["by_order"] = by_order
    _set_replans_state(decision, state)
    save_decision(decision)
    if record_decision is not None:
        try:
            from minions.sprint_audit.lead import lead_decision_for_replan

            record_decision(
                lead_decision_for_replan(
                    original_task_id=str(task.id),
                    replacement_task_id=str(replacement.id),
                    project=task.project,
                )
            )
        except Exception:  # noqa: BLE001 - the lead record never blocks a replan
            logger.warning("lead decision record failed for replan of %s", task.id, exc_info=True)
    return ReplanOutcome(status="replanned", replacement_id=str(replacement.id), **base)  # type: ignore[arg-type]


def _cached_fact(
    cache: dict[str, Any], key: str, fn: Callable[[Decision], Any], decision: Decision
) -> Any:
    """One lazily-read gate fact per sprint; an unread fact stays None
    (unknown is never a violation, and the symbol gate stays inert)."""
    if key not in cache:
        try:
            cache[key] = fn(decision)
        except Exception:  # noqa: BLE001 - unread facts: gates stay inert
            cache[key] = None
    return cache[key]


# ---- the sweep pass -------------------------------------------------------------


def evaluate_replans(
    *,
    decisions: Iterable[Decision],
    tasks_for: Callable[[Decision], Sequence[Task]],
    window_for: Callable[[Decision], SprintWindow | None],
    profile_for: Callable[[Decision], ProjectProfile | None],
    symbol_lookup_for: Callable[[Decision], SymbolLookup | None] | None = None,
    ref_lookup_for: Callable[[Decision], RefLookup | None] | None = None,
    facts_for: Callable[[Decision], PlanFacts | None] | None = None,
    create_task: Callable[[Decision, PlanItem, TaskCategory], Task],
    save_task: Callable[[Task], Any],
    save_decision: Callable[[Decision], Any],
    record_decision_for: Callable[[Decision], Callable[[Any], Any] | None] | None = None,
    now: datetime | None = None,
) -> list[ReplanOutcome]:
    """Replan the blocked tasks of every in-window sprint among the newest
    sprints per project (the sprint audit's candidate set). Never raises:
    a replan failure must not fail the sweep. Returns the outcomes, in
    candidate order."""
    from minions.sprint_audit.close import candidates

    now = now or datetime.now(tz=UTC)
    outcomes: list[ReplanOutcome] = []
    for c in candidates(list(decisions)):
        d = c.decision
        try:
            tasks = list(tasks_for(d))
            if not any(t.status == "blocked" for t in tasks):
                continue
            window = window_for(d)
            window_open = window is not None and window.is_open(now)
            cache: dict[str, Any] = {}
            for task in list(tasks):
                if task.status != "blocked":
                    continue
                outcome = attempt_replan(
                    task,
                    d,
                    tasks,
                    window_open=window_open,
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
                outcomes.append(outcome)
                if outcome.status == "replanned":
                    # Later blocked tasks in this sprint must see the
                    # replacement when their caps are counted; create_task
                    # persisted it, so re-read the sprint's tasks.
                    try:
                        tasks = list(tasks_for(d))
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001 - a replan failure never fails the sweep
            logger.warning("replan pass failed for sprint %s", d.id, exc_info=True)
            continue
    return outcomes


# Re-exported for callers that build a file lookup for PlanFacts.
__all__ = [
    "ATTEMPT_KEY",
    "MAX_REPLANS_PER_ORDER",
    "MAX_REPLANS_PER_SPRINT",
    "REPLANS_KEY",
    "ReplanOutcome",
    "attempt_replan",
    "evaluate_replans",
    "narrowed_item",
    "replan_available",
    "replacement_plan",
    "replans_state",
]
