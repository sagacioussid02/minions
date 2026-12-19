"""The settled sprint goal in planning (ten-sprint-plan D6).

The plan's goal is the settled goal, word for word: a plan that changes it
gets the corrective retry, and the text is restored either way. When the goal
is not confirmed by the owner, the sprint holds no high-risk item: the crew
states each item's risk, and high-risk items are dropped and named.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from minions.models.sprint_plan import PlanItem, StructuredSprintPlan

if TYPE_CHECKING:
    from minions.goals.settle import SettledGoal

SECTIONS = ("features", "bugs", "tech_debt", "ops", "docs")

_WHO = {
    "owner": "set by the owner",
    "confirmed": "confirmed by the owner",
    "unconfirmed": "chosen by the CTO, PO and PE; the owner did not confirm it",
}


def goal_note(goal: SettledGoal | None) -> str:
    """What the planning crew is told about the sprint's goal."""
    if goal is None:
        return ""
    lines = [
        f"\n\n## The sprint goal ({_WHO[goal.source]})",
        f'Use this as the plan\'s "goal", exactly as written: {goal.text}',
        "Plan items that serve it.",
    ]
    if goal.source == "unconfirmed":
        lines.append(
            'Give every item a "risk" field: "low", "medium" or "high". This sprint holds '
            "no high-risk item; leave high-risk work for a sprint the owner confirms."
        )
    return "\n".join(lines)


def _walk(items: list[PlanItem]) -> list[PlanItem]:
    out: list[PlanItem] = []
    for item in items:
        out.append(item)
        out.extend(_walk(item.subtasks))
    return out


def goal_violations(plan: StructuredSprintPlan, goal: SettledGoal | None) -> list[str]:
    """For the corrective retry."""
    if goal is None:
        return []
    out: list[str] = []
    if plan.goal.strip() != goal.text.strip():
        out.append(f"the goal must be exactly the settled goal: {goal.text!r}")
    if goal.source == "unconfirmed":
        items = [i for s in SECTIONS for i in _walk(getattr(plan, s))]
        if high := [i.title for i in items if i.risk == "high"]:
            out.append("the goal is not confirmed, so no high-risk item: " + "; ".join(high[:5]))
        if unstated := [i.title for i in items if i.risk is None]:
            out.append("state each item's risk (low, medium or high): " + "; ".join(unstated[:5]))
    return out


def _drop_high(items: list[PlanItem], dropped: list[str]) -> list[PlanItem]:
    kept: list[PlanItem] = []
    for item in items:
        if item.risk == "high":
            dropped.append(item.title)
            continue
        kept.append(item.model_copy(update={"subtasks": _drop_high(item.subtasks, dropped)}))
    return kept


def enforce_goal(
    plan: StructuredSprintPlan,
    goal: SettledGoal | None,
    *,
    direction: Any = None,
    sprint_number: int | None = None,
) -> tuple[StructuredSprintPlan, list[str]]:
    """The settled goal restored and stamped, the milestone named, and with an
    unconfirmed goal, high-risk items dropped. Returns (plan, notes)."""
    update: dict[str, Any] = {}
    notes: list[str] = []
    if direction is not None and sprint_number is not None:
        m = direction.body.milestone_for(sprint_number)
        if m is not None:
            update["milestone"] = m.name
    if goal is not None:
        if plan.goal.strip() != goal.text.strip():
            notes.append("the goal was restored to the settled goal")
        update["goal"] = goal.text
        update["goal_source"] = goal.source
        if goal.source == "unconfirmed":
            dropped: list[str] = []
            for s in SECTIONS:
                update[s] = _drop_high(getattr(plan, s), dropped)
            if dropped:
                notes.append(
                    f"dropped {len(dropped)} high-risk item(s) because the goal is not "
                    "confirmed: " + "; ".join(dropped)
                )
    return (plan.model_copy(update=update) if update else plan), notes
