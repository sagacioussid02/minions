"""project-direction B5: planning traces each item to a milestone."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.crews import planning
from minions.crews.planning import _sprint_context_block, run_planning_crew
from minions.direction.model import DirectionRecord, ProjectDirection
from minions.direction.planning import (
    NO_DIRECTION_BLOCK,
    brief_block,
    enforce_milestones,
    milestone_violations,
    off_roadmap_count,
)
from minions.direction.store import DirectionStore
from minions.models.decision import Decision
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import StructuredSprintPlan
from minions.scheduled.weekly_planning import direction_in_use
from tests.test_direction_model import body

REPO_ROOT = Path(__file__).resolve().parents[1]


def _rec(status: str = "approved", project: str = "Demo") -> DirectionRecord:
    return DirectionRecord(
        tenant_id="t",
        project=project,
        version=2,
        status=status,  # type: ignore[arg-type]
        body=ProjectDirection.model_validate(body()),
    )


def _plan(**over: Any) -> StructuredSprintPlan:
    data: dict[str, Any] = {
        "goal": "g",
        "features": [
            {"title": "Round half-even", "milestone": "solid core "},
            {"title": "Add a CLI", "milestone": "World domination"},
            {"title": "Ship examples", "milestone": "Adoption",
             "subtasks": [{"title": "One example", "milestone": "nope"}]},
        ],
        "bugs": [{"title": "Fix negative zero"}],
    }  # fmt: skip
    data.update(over)
    return StructuredSprintPlan.model_validate(data)


def test_the_brief_names_the_direction_and_this_sprints_milestone() -> None:
    text = brief_block(_rec(), 7)
    assert "v2, approved" in text
    assert "'Solid core' (sprints 4 to 6)" in text and "'Reach' (sprints 11 to 13)" in text
    assert "This sprint falls in the milestone 'Adoption'." in text


def test_a_draft_is_labelled_and_a_sprint_past_the_horizon_says_replan() -> None:
    text = brief_block(_rec(status="draft"), 14)
    assert "Draft, not approved" in text
    assert "a re-plan is due" in text


def test_no_direction_says_so() -> None:
    assert brief_block(None, 3) == NO_DIRECTION_BLOCK


def test_unknown_milestones_are_violations() -> None:
    (v,) = milestone_violations(_plan(), _rec())
    assert "Add a CLI ('World domination')" in v and "One example ('nope')" in v
    assert "Round half-even" not in v  # case and spaces don't matter


def test_after_the_retry_unknown_becomes_off_roadmap_never_dropped() -> None:
    plan, notes = enforce_milestones(_plan(), _rec())
    assert [i.milestone for i in plan.features] == ["Solid core", None, "Adoption"]
    assert plan.features[2].subtasks[0].milestone is None
    assert plan.total_items() == 4
    assert plan.direction_version == 2
    assert len(notes) == 2
    assert off_roadmap_count(plan) == 2  # the CLI item and the bug


def test_without_a_direction_items_carry_no_milestone() -> None:
    plan, notes = enforce_milestones(_plan(), None)
    assert all(i.milestone is None for i in plan.features)
    assert plan.direction_version is None and len(notes) == 4  # subtask included


def test_a_blank_milestone_is_off_roadmap() -> None:
    plan = _plan(features=[{"title": "x", "milestone": "  "}, {"title": "y", "milestone": 3}])
    assert [i.milestone for i in plan.features] == [None, None]


def test_the_direction_is_its_own_prompt_section_not_operator_guidance() -> None:
    block = _sprint_context_block(5, direction_note="PROJECT DIRECTION (v2, approved).")
    assert "## Project direction\nPROJECT DIRECTION" in block


def test_live_planning_briefs_retries_and_enforces(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    seen: dict[str, Any] = {}

    def debate(**kwargs: Any) -> str:
        seen["note"] = kwargs["direction_note"]
        seen["guidance"] = kwargs["manifest"].planning_guidance or ""
        return (
            '{"goal":"g","features":[{"title":"Round half-even","milestone":"Solid core"},'
            '{"title":"Add a CLI","milestone":"World domination"}],'
            '"docs":[{"title":"Update README"}]}'
        )

    def retry(**kwargs: Any) -> None:
        seen["violations"] = kwargs["violations"]
        seen["retry_note"] = kwargs["direction_note"]

    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", debate)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", retry)
    decision = run_planning_crew(
        manifest, dry_run=False, api_key="test", sprint_number=5, direction=_rec()
    )
    assert "milestone 'Solid core'" in seen["note"] and seen["retry_note"] == seen["note"]
    assert "PROJECT DIRECTION" not in seen["guidance"]
    assert any("unknown milestone" in v for v in seen["violations"])
    plan = decision.structured_plan
    assert plan is not None
    assert [i.milestone for i in plan.features] == ["Solid core", None]
    assert plan.direction_version == 2
    assert "Direction: off-roadmap" in decision.rationale
    again = Decision.model_validate(decision.model_dump(mode="json"))
    assert again.structured_plan is not None
    assert again.structured_plan.features[0].milestone == "Solid core"


def test_a_direction_for_another_project_is_ignored() -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    decision = run_planning_crew(manifest, dry_run=True, direction=_rec(project="Other"))
    assert decision.structured_plan is not None
    assert decision.structured_plan.direction_version is None


def test_planning_uses_the_approved_direction_else_the_draft(tmp_path: Path) -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml").model_copy(
        update={"tenant_id": "t"}
    )
    store = DirectionStore(tmp_path / "d.json")
    assert direction_in_use(store, manifest) is None
    d = ProjectDirection.model_validate(body())
    store.create("t", manifest.name, d)
    rec = direction_in_use(store, manifest)
    assert rec is not None and rec.status == "draft"


def test_a_direction_store_outage_never_blocks_planning() -> None:
    class Broken:
        def history(self, *_a: object) -> list[DirectionRecord]:
            raise RuntimeError("no table")

    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml").model_copy(
        update={"tenant_id": "t"}
    )
    assert direction_in_use(Broken(), manifest) is None  # type: ignore[arg-type]
