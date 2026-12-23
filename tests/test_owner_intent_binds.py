"""First-user test M2/M5: the owner's intent binds the plan and the work.

On Dec 23 the owner set Sprint 0 = "Fix the countWords bug and add CLI
tests", Sprint 1 = "Add the --top N option", and the non-goal "no new
dependencies". The crew's Sprint 0 opened with --top N ("re-introduced now
... because the sprint plan requires at least one feature"), proposed
click, bundled four tasks into one PR, ran one engineer of a two-engineer
team, and HQ's history credited the owner with the crew's goal edit.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from minions.crews.plan_goal import non_goals_from_answers, owner_intent_note
from minions.models.task import Task
from minions.war_room.fanout import pick_tasks, serves_goal

T0 = datetime(2026, 12, 23, 3, 41, tzinfo=UTC)
DECISION = uuid4()

ANSWERS = """# Project dossier (onboarding Q&A)

## Purpose
A tiny word counter.

## Primary users
Me.

## Top features this month
--top N

## Non-goals
No web UI, no new dependencies.
"""


def _task(title: str, category: str, minutes: int) -> Task:
    return Task(
        decision_id=DECISION,
        project="wordtally",
        category=category,  # type: ignore[arg-type]
        title=title,
        description=title,
        owner_role="engineer",
        owner_agent_id="engineer@wordtally",
        created_at=T0 + timedelta(minutes=minutes),
    )


# --- planning sees the owner's other decisions -----------------------------


def test_later_sprint_goals_and_non_goals_reach_planning() -> None:
    note = owner_intent_note([(1, "Add the --top N option")], non_goals_from_answers(ANSWERS))
    assert "## Work the owner put in later sprints (do not plan it now)" in note
    assert "- Sprint 1: Add the --top N option" in note
    assert "## The owner's non-goals (hard limits)" in note
    assert "no new dependencies" in note


def test_nothing_decided_adds_nothing() -> None:
    assert owner_intent_note([], "") == ""
    assert owner_intent_note([], "(not provided)") == ""


def test_non_goals_are_read_from_the_onboarding_answers() -> None:
    assert non_goals_from_answers(ANSWERS) == "No web UI, no new dependencies."
    assert non_goals_from_answers("## Purpose\nx\n") == ""


# --- the sprint goal's tasks run first --------------------------------------


GOAL = "Fix the countWords bug and add CLI tests"


def test_goal_serving_task_goes_before_the_older_feature() -> None:
    feature = _task("Implement --top N flag", "feature", 0)
    bug = _task("Fix countWords whitespace miscount", "bug", 1)
    tests = _task("Add CLI integration tests", "docs", 2)
    claims, parked = pick_tasks([feature, bug, tests], None, goal=GOAL)
    assert claims == [bug]
    assert parked == []
    assert not serves_goal(feature, GOAL)
    assert serves_goal(tests, GOAL)


def test_without_a_goal_the_oldest_task_still_goes_first() -> None:
    feature = _task("Implement --top N flag", "feature", 0)
    bug = _task("Fix countWords whitespace miscount", "bug", 1)
    assert pick_tasks([feature, bug], None) == ([feature], [])


# --- a tenant's team seats are found ----------------------------------------


def test_seats_for_finds_a_tenant_manifest(monkeypatch: object) -> None:
    import minions.models.manifest as manifest_mod
    from minions.agents import roster

    tenant = "11111111-1111-4111-8111-111111111111"
    fake = SimpleNamespace(name="wordtally")
    monkeypatch.setattr(  # type: ignore[attr-defined]
        manifest_mod, "load_active_manifests", lambda _p: {f"{tenant}:wordtally": fake}
    )
    from minions.models.roles import Role

    monkeypatch.setattr(  # type: ignore[attr-defined]
        roster,
        "project_role_slots",
        lambda m: [Role("engineer"), Role("engineer")] if m is fake else [],
    )
    assert roster.seats_for("engineer", "wordtally", tenant) == 2
    # The plain-name lookup, all that existed before, misses it.
    assert roster.seats_for("engineer", "wordtally") == 1
