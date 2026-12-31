"""Planning traces to the direction (openspec project-direction B5).

The planning crew is told the direction in use (approved, else the draft,
labelled as such) and the milestone the sprint falls in. Each item names a
milestone or is off-roadmap. A milestone name the direction does not have is
a violation the crew gets one retry to fix; what is still unknown after that
becomes off-roadmap, never dropped. Planning never waits for a direction.
"""

from __future__ import annotations

from collections.abc import Iterator

from minions.direction.model import DirectionRecord
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan

NO_DIRECTION_BLOCK = "PROJECT DIRECTION: none exists yet. Leave every item's `milestone` field out."


def _items(plan: StructuredSprintPlan) -> Iterator[PlanItem]:
    for section in (plan.features, plan.bugs, plan.tech_debt, plan.ops, plan.docs):
        yield from section


def _all_items(plan: StructuredSprintPlan) -> Iterator[PlanItem]:
    def walk(item: PlanItem) -> Iterator[PlanItem]:
        yield item
        for sub in item.subtasks:
            yield from walk(sub)

    for item in _items(plan):
        yield from walk(item)


def brief_block(rec: DirectionRecord | None, sprint_number: int | None) -> str:
    """What the planning crew is told about the direction."""
    if rec is None:
        return NO_DIRECTION_BLOCK
    d = rec.body
    label = "approved" if rec.status == "approved" else "Draft, not approved"
    lines = [
        f"PROJECT DIRECTION (v{rec.version}, {label}). Vision: {d.vision}",
        "Goals: " + "; ".join(g.text for g in d.goals),
        "Milestones: "
        + "; ".join(
            f"{m.name!r} (sprints {d.starts_at_sprint + m.sprints[0] - 1} to "
            f"{d.starts_at_sprint + m.sprints[1] - 1}): {m.theme}"
            for m in d.milestones
        ),
    ]
    current = d.milestone_for(sprint_number) if sprint_number is not None else None
    if current is not None:
        lines.append(f"This sprint falls in the milestone {current.name!r}.")
        if current.outcomes:
            lines.append("Its outcomes: " + "; ".join(current.outcomes))
    elif sprint_number is not None:
        lines.append("This sprint is outside the direction's 10 sprints; a re-plan is due.")
    lines.append(
        "Give every item a `milestone` field with one of the milestone names above, "
        "exactly as written, or leave it out if the item is off-roadmap. Bugs, "
        "security fixes and small upkeep may be off-roadmap."
    )
    return "\n".join(lines)


def _canonical(rec: DirectionRecord) -> dict[str, str]:
    return {m.name.strip().lower(): m.name for m in rec.body.milestones}


def milestone_violations(plan: StructuredSprintPlan, rec: DirectionRecord | None) -> list[str]:
    """Items naming a milestone the direction does not have (one retry)."""
    known = _canonical(rec) if rec is not None else {}
    bad = [
        f"{i.title} ({i.milestone!r})"
        for i in _all_items(plan)
        if i.milestone is not None and i.milestone.strip().lower() not in known
    ]
    if not bad:
        return []
    if rec is None:
        return ["no project direction exists, so items carry no milestone: " + "; ".join(bad[:5])]
    names = ", ".join(repr(m.name) for m in rec.body.milestones)
    return [f"unknown milestone (use one of {names} or leave it out): " + "; ".join(bad[:5])]


def enforce_milestones(
    plan: StructuredSprintPlan, rec: DirectionRecord | None
) -> tuple[StructuredSprintPlan, list[str]]:
    """Final pass: a known name is written as the direction spells it; an
    unknown one becomes off-roadmap (None). Returns a copy and a note per
    change, and stamps the direction version the plan was made against."""
    out = plan.model_copy(deep=True)
    known = _canonical(rec) if rec is not None else {}
    notes: list[str] = []
    for item in _all_items(out):
        if item.milestone is None:
            continue
        name = known.get(item.milestone.strip().lower())
        if name is None:
            notes.append(f"off-roadmap (unknown milestone {item.milestone!r}): {item.title}")
        item.milestone = name
    out.direction_version = rec.version if rec is not None else None
    return out, notes


def off_roadmap_count(plan: StructuredSprintPlan) -> int:
    """Top-level items with no milestone."""
    return sum(1 for i in _items(plan) if i.milestone is None)
