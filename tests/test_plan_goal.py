"""ten-sprint-plan task 7: planning uses the settled sprint goal."""

from __future__ import annotations

from typing import Any

import pytest

from minions.crews.plan_goal import enforce_goal, goal_note, goal_violations
from minions.direction.model import DirectionRecord
from minions.goals.settle import SettledGoal
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from tests.test_direction_model import body


def _plan(goal: str = "Crew words", **sections: Any) -> StructuredSprintPlan:
    base: dict[str, Any] = {
        "goal": goal,
        "features": [
            {"title": "Card checkout", "risk": "high"},
            {
                "title": "Receipt email",
                "risk": "low",
                "subtasks": [{"title": "Rewrite auth", "risk": "high"}],
            },
        ],
        "bugs": [{"title": "Fix rounding", "risk": "Medium"}],
    }
    base.update(sections)
    return StructuredSprintPlan.model_validate(base)


OWNER = SettledGoal(5, "Exactly the owner's words", "owner")
UNCONFIRMED = SettledGoal(5, "Take card payments behind a flag", "unconfirmed", "q1")


def test_item_risk_is_parsed_leniently() -> None:
    p = _plan()
    assert p.bugs[0].risk == "medium"
    assert PlanItem.model_validate({"title": "x", "risk": "scary"}).risk is None


def test_the_crew_is_told_the_goal_and_its_source() -> None:
    assert goal_note(None) == ""
    note = goal_note(OWNER)
    assert "set by the owner" in note and "Exactly the owner's words" in note
    assert "no high-risk item" not in note
    assert "no high-risk item" in goal_note(UNCONFIRMED)


def test_a_changed_goal_is_a_violation_and_is_restored_word_for_word() -> None:
    p = _plan()
    assert goal_violations(p, OWNER) == [
        'the goal must be exactly the settled goal: "Exactly the owner\'s words"'
    ]
    fixed, notes = enforce_goal(p, OWNER)
    assert fixed.goal == "Exactly the owner's words" and fixed.goal_source == "owner"
    assert notes == ["the goal was restored to the settled goal"]
    assert fixed.total_items() == p.total_items()  # an owner goal drops nothing


def test_unconfirmed_drops_high_risk_items_and_says_so() -> None:
    p = _plan(goal=UNCONFIRMED.text)
    violations = goal_violations(p, UNCONFIRMED)
    assert any("no high-risk item" in v for v in violations)
    fixed, notes = enforce_goal(p, UNCONFIRMED)
    assert [i.title for i in fixed.features] == ["Receipt email"]
    assert fixed.features[0].subtasks == []
    assert fixed.goal_source == "unconfirmed"
    assert notes and "dropped 2 high-risk item(s)" in notes[0]
    assert "Card checkout" in notes[0] and "Rewrite auth" in notes[0]


def test_unstated_risk_gets_the_retry_when_unconfirmed() -> None:
    p = _plan(goal=UNCONFIRMED.text, features=[{"title": "No risk said"}], bugs=[])
    assert goal_violations(p, UNCONFIRMED) == [
        "state each item's risk (low, medium or high): No risk said"
    ]
    assert goal_violations(p, SettledGoal(5, UNCONFIRMED.text, "confirmed")) == []


def test_the_plan_names_the_milestone_it_serves() -> None:
    rec = DirectionRecord.model_validate(
        {
            "tenant_id": "t",
            "project": "demo",
            "version": 1,
            "status": "approved",
            "body": body(starts_at_sprint=4),
        }
    )
    fixed, _ = enforce_goal(_plan(), None, direction=rec, sprint_number=4)
    assert fixed.milestone == rec.body.milestones[0].name
    assert fixed.goal_source is None and fixed.goal == "Crew words"


@pytest.mark.parametrize(
    ("source", "label"),
    [("owner", "Set by you"), ("confirmed", "Confirmed by you"), ("unconfirmed", "Not confirmed")],
)
def test_the_proposal_shows_the_source(source: str, label: str) -> None:
    p = _plan().model_copy(update={"goal_source": source})
    md = p.render_markdown()
    assert md.splitlines()[0].startswith("**Sprint goal:**")
    assert md.splitlines()[1].startswith(f"_{label}")
    assert "_" not in _plan().render_markdown().splitlines()[1]


def test_dry_run_planning_uses_the_settled_goal() -> None:
    from minions.crews.planning import run_planning_crew
    from minions.models.manifest import load_manifest
    from tests.test_planning_crew import REPO_ROOT

    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    d = run_planning_crew(manifest, dry_run=True, sprint_number=5, goal=OWNER)
    assert d.structured_plan is not None
    assert d.structured_plan.goal == "Exactly the owner's words"
    assert d.structured_plan.goal_source == "owner"
