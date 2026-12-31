"""#299 chunk 3: a repo with nothing documented to do gets a small, concrete sprint."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from minions.crews import planning
from minions.crews.plan_grounding import cap_items, small_repo_violations
from minions.crews.planning import run_planning_crew
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import (
    SMALL_REPO_CAP,
    IssueRef,
    ProjectProfile,
    StackFacts,
    TasksMdSummary,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _profile(**over: object) -> ProjectProfile:
    """A one-script Python repo: nothing open, nothing left in tasks.md."""
    base: dict[str, object] = {
        "project": "demo-site",
        "source_kind": "github",
        "source_path": "/tmp/demo-site",
        "repo": "acme-labs/demo-site",
        "stack": StackFacts(kinds=["python"], run_hint="python hello.py"),
        "has_ci": True,  # keep the CI rule out of these tests
        "github_facts": True,
    }
    base.update(over)
    return ProjectProfile.model_validate(base)


def test_small_means_nothing_documented_and_known() -> None:
    assert _profile().is_small
    assert not _profile(github_facts=False).is_small  # no issues read: unknown, not small
    assert _profile(github_facts=False, source_kind="local").is_small
    assert not _profile(open_issues=[IssueRef(number=9, title="Add a changelog")]).is_small
    assert not _profile(todo_count=3).is_small
    tasks = TasksMdSummary(path="tasks.md", total=2, done=1, remaining=1)
    assert not _profile(tasks_md=tasks).is_small


def test_the_facts_tell_the_planner_the_cap() -> None:
    assert f"Propose at most {SMALL_REPO_CAP} items" in _profile().to_planning_context()
    busy = _profile(open_issues=[IssueRef(number=9, title="x")])
    assert "Small repo" not in busy.to_planning_context()


@pytest.mark.parametrize(
    ("title", "names_a_file"),
    [
        ("Add a CI workflow", False),
        ("Improve the docs, e.g. setup steps", False),
        ("Add .github/workflows/ci.yml running python hello.py", True),
        ("Document usage in README", True),
        ("Add docs/setup.md", True),
        ("Add a .gitignore entry for __pycache__", True),
    ],
)
def test_items_must_name_the_file_they_change(title: str, names_a_file: bool) -> None:
    plan = StructuredSprintPlan(goal="g", docs=[PlanItem(title=title)])
    assert (small_repo_violations(plan) == []) is names_a_file


def test_cap_keeps_the_first_items_in_section_order() -> None:
    plan = StructuredSprintPlan(
        goal="g",
        features=[PlanItem(title="Add hello_test.py")],
        bugs=[PlanItem(title="Fix README typo")],
        docs=[PlanItem(title="Add CHANGELOG.md")],
    )
    kept, dropped = cap_items(plan, 2)
    assert [i.title for i in kept.features + kept.bugs + kept.docs] == [
        "Add hello_test.py",
        "Fix README typo",
    ]
    assert dropped == ['"Add CHANGELOG.md" (over the 2-item cap for a small repo)']


def _manifest():
    return load_manifest(REPO_ROOT / "projects" / "demo.yaml")


def _json(**sections: list[str]) -> str:
    return json.dumps({"goal": "g", **{k: [{"title": t} for t in v] for k, v in sections.items()}})


def test_one_concrete_item_needs_no_category_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        planning, "_run_debate_planning_pipeline", lambda **_k: _json(docs=["Add CHANGELOG.md"])
    )
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **k: calls.append(k))
    decision = run_planning_crew(_manifest(), dry_run=False, api_key="k", profile=_profile())
    assert calls == []  # no "needs ≥1 feature/tech_debt/ops/bugs" retry on a small repo
    assert decision.structured_plan is not None
    assert decision.structured_plan.total_items() == 1


def test_vague_and_extra_items_are_dropped_and_named(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _json(
        features=["Add hello_test.py with pytest", "Stand up a contributor journey"],
        ops=["Add .github/workflows/ci.yml"],
        docs=["Add CHANGELOG.md"],
    )
    seen: dict[str, object] = {}
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **_k: out)
    monkeypatch.setattr(
        planning, "_retry_manager_synthesis", lambda **k: seen.update(k)
    )  # retry fails: the deterministic pass decides
    decision = run_planning_crew(_manifest(), dry_run=False, api_key="k", profile=_profile())
    violations = seen["violations"]
    assert any("names no file" in v for v in violations)  # type: ignore[union-attr]
    assert any("at most 2 items (got 4)" in v for v in violations)  # type: ignore[union-attr]
    plan = decision.structured_plan
    assert plan is not None
    # D3: the CI item is dropped as a forbidden-path deliverable, so the
    # CHANGELOG item survives under the cap instead of being capped out.
    assert [i.title for i in plan.features + plan.ops + plan.docs] == [
        "Add hello_test.py with pytest",
        "Add CHANGELOG.md",
    ]
    assert (
        '"Stand up a contributor journey" (records no planned scope (files) '
        "and names no file it changes)"
    ) in decision.rationale
    assert (
        '"Add .github/workflows/ci.yml" (deliverable is on a path the engineer '
        "is forbidden to change: .github/workflows/ci.yml)"
    ) in decision.rationale


def test_a_busy_repo_has_no_category_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    # work-orders-plan-gate D4: the composition floor is gone for every
    # repo — a single grounded docs item is a valid plan, no retry.
    calls: list[object] = []
    busy = _profile(open_issues=[IssueRef(number=9, title="Add a changelog")])
    monkeypatch.setattr(
        planning, "_run_debate_planning_pipeline", lambda **_k: _json(docs=["Add CHANGELOG.md"])
    )
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **k: calls.append(k))
    decision = run_planning_crew(_manifest(), dry_run=False, api_key="k", profile=busy)
    assert calls == []
    assert decision.structured_plan is not None
    assert decision.structured_plan.total_items() == 1
