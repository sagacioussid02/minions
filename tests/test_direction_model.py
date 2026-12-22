"""project-direction B1/B2: the direction's shape and its store's rules."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from minions.direction.model import ProjectDirection
from minions.direction.store import DirectionConflictError, DirectionStore, in_use
from minions.models.decision import DecisionType


def body(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "starts_at_sprint": 4,
        "vision": "A tiny money library that people trust. It formats and splits amounts correctly.",
        "goals": [
            {"text": "Correct rounding", "check": "Property tests cover every currency"},
            {"text": "Easy to adopt", "check": "A new user formats money from the README alone"},
        ],
        "milestones": [
            {"name": "Solid core", "theme": "Correctness", "sprints": [1, 3], "outcomes": ["x"]},
            {"name": "Adoption", "theme": "Docs and examples", "sprints": [4, 7]},
            {"name": "Reach", "theme": "More currencies", "sprints": [8, 10]},
        ],
        "next_sprints": [
            {"sprint": 1, "items": [{"title": "Round half-even", "milestone": "Solid core"}]},
            {"sprint": 2, "items": [{"title": "Split by weights", "milestone": "Solid core"}]},
        ],
    }
    base.update(over)
    return base


def test_a_valid_direction() -> None:
    d = ProjectDirection.model_validate(body())
    assert d.replan_at_sprint == 14
    assert d.milestone_for(4) is not None and d.milestone_for(4).name == "Solid core"  # type: ignore[union-attr]
    assert d.milestone_for(13) is not None and d.milestone_for(13).name == "Reach"  # type: ignore[union-attr]
    assert d.milestone_for(14) is None


@pytest.mark.parametrize(
    "over",
    [
        {"vision": "One. Two. Three. Four."},
        {"goals": [{"text": "a", "check": "b"}]},
        {"milestones": body()["milestones"][:2]},
        {
            "milestones": [
                {"name": "A", "theme": "t", "sprints": [1, 3]},
                {"name": "B", "theme": "t", "sprints": [5, 7]},
                {"name": "C", "theme": "t", "sprints": [8, 10]},
            ]
        },
        {
            "milestones": [
                {"name": "A", "theme": "t", "sprints": [1, 3]},
                {"name": "B", "theme": "t", "sprints": [4, 7]},
                {"name": "C", "theme": "t", "sprints": [8, 12]},
            ]
        },
        {"next_sprints": body()["next_sprints"][:1]},
        {
            "next_sprints": [
                {"sprint": 1, "items": [{"title": "x", "milestone": "Nowhere"}]},
                body()["next_sprints"][1],
            ]
        },
        {"due_date": "2027-01-01"},
    ],
)
def test_limits_are_enforced(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ProjectDirection.model_validate(body(**over))


@pytest.mark.parametrize(
    "text",
    [
        "Ship by March",
        "Done in 3 weeks",
        "Launch on 2027-02-01",
        "Beta in Q1 2027",
        "Release Jan 15",
    ],
)
def test_dates_are_refused(text: str) -> None:
    with pytest.raises(ValidationError, match="names sprints, not dates"):
        ProjectDirection.model_validate(body(vision=text))


def test_sprint_numbers_are_fine() -> None:
    ProjectDirection.model_validate(body(vision="Sprints 1 to 3 make the core solid."))


def test_roadmap_is_a_decision_type() -> None:
    assert DecisionType("roadmap") is DecisionType.ROADMAP


def test_store_versions_one_in_flight_and_supersede(tmp_path: Path) -> None:
    store = DirectionStore(tmp_path / "d.json")
    d = ProjectDirection.model_validate(body())
    first = store.create("t", "p", d)
    assert first.version == 1 and first.status == "draft"
    with pytest.raises(DirectionConflictError):
        store.create("t", "p", d)
    assert in_use(store.history("t", "p")) == first  # a draft is used until one is approved

    approved = store.approve(first.id)
    assert approved.status == "approved" and approved.approved_at is not None
    second = store.create("t", "p", d)
    assert second.version == 2
    assert in_use(store.history("t", "p")).id == first.id  # type: ignore[union-attr]

    store.approve(second.id)
    by_version = {r.version: r for r in store.history("t", "p")}
    assert by_version[1].status == "superseded" and by_version[1].superseded_at is not None
    assert by_version[2].status == "approved"
    with pytest.raises(ValueError, match="superseded"):
        store.approve(first.id)


def test_an_owner_edit_saves_a_new_approved_version(tmp_path: Path) -> None:
    store = DirectionStore(tmp_path / "d.json")
    d = ProjectDirection.model_validate(body())
    store.approve(store.create("t", "p", d).id)
    store.create("t", "p", d)  # a re-plan in flight
    edited = store.create("t", "p", d, status="approved")  # the owner's own edit
    assert edited.status == "approved" and edited.version == 3


def test_only_in_flight_versions_change(tmp_path: Path) -> None:
    store = DirectionStore(tmp_path / "d.json")
    rec = store.create("t", "p", ProjectDirection.model_validate(body()))
    proposed = store.update(rec.model_copy(update={"status": "proposed"}))
    assert proposed.status == "proposed"
    store.approve(rec.id)
    with pytest.raises(ValueError):
        store.update(store.get(rec.id).model_copy(update={"status": "draft"}))  # type: ignore[union-attr]


def test_projects_and_tenants_are_separate(tmp_path: Path) -> None:
    store = DirectionStore(tmp_path / "d.json")
    d = ProjectDirection.model_validate(body())
    store.create("t", "p", d)
    store.create("t", "q", d)
    store.create("u", "p", d)
    assert [len(store.history(t, p)) for t, p in (("t", "p"), ("t", "q"), ("u", "p"))] == [1, 1, 1]
