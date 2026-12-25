"""work-orders-plan-gate task 4 (D4): the composition contract is replaced
by the work-order contract.

There is no category floor any more — sections may be empty and an uneven
plan is valid. In its place, one completeness rule in the grounding pass,
for every repo: an executable item that records no planned scope (``files``
empty across the item and its subtasks, and no file named in its text) is
a violation and follows the retry-then-drop path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from minions.crews import planning
from minions.crews.plan_grounding import PLANNER_VERSION, grounding_violations
from minions.crews.planning import run_planning_crew
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import IssueRef, ProjectProfile, StackFacts

REPO_ROOT = Path(__file__).resolve().parents[1]

NO_SCOPE = "records no planned scope (files) and names no file it changes"


def _profile(**over: object) -> ProjectProfile:
    """A busy Node repo (an open issue, so never "small")."""
    base: dict[str, object] = {
        "project": "ts-tally",
        "source_kind": "github",
        "source_path": "/tmp/ts-tally",
        "repo": "acme-labs/ts-tally",
        "stack": StackFacts(kinds=["node"], run_hint="npm test"),
        "has_ci": True,  # keep the CI rule out of these tests
        "open_issues": [IssueRef(number=9, title="Add a changelog")],
        "github_facts": True,
    }
    base.update(over)
    return ProjectProfile.model_validate(base)


def _plan(**sections: list[PlanItem]) -> StructuredSprintPlan:
    return StructuredSprintPlan.model_validate(
        {"goal": "g", **{k: [i.model_dump() for i in v] for k, v in sections.items()}}
    )


def _reasons(plan: StructuredSprintPlan) -> list[str]:
    return [v.reason for v in grounding_violations(plan, _profile())]


# ---- (a) an uneven plan is valid ---------------------------------------------


def test_uneven_plan_has_no_grounding_violations() -> None:
    plan = _plan(
        features=[
            PlanItem(title="Add formatMoney helper", files=["src/index.ts"]),
            PlanItem(title="Fix tally rounding", files=["src/tally.ts"]),
        ]
    )
    assert plan.docs == [] and plan.ops == [] and plan.bugs == []
    assert _reasons(plan) == []


def _manifest():
    return load_manifest(REPO_ROOT / "projects" / "demo.yaml")


def _json(**sections: list[dict[str, object]]) -> str:
    return json.dumps({"goal": "g", **sections})


def test_uneven_plan_passes_planning_without_a_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _json(
        features=[
            {"title": "Add formatMoney helper", "files": ["src/index.ts"]},
            {"title": "Fix tally rounding", "files": ["src/tally.ts"]},
        ]
    )
    calls: list[object] = []
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **_k: out)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **k: calls.append(k))
    decision = run_planning_crew(_manifest(), dry_run=False, api_key="k", profile=_profile())
    assert calls == []  # no composition violation, so no corrective retry
    assert decision.structured_plan is not None
    assert decision.structured_plan.total_items() == 2
    assert decision.structured_plan.docs == []
    assert decision.structured_plan.ops == []
    assert decision.structured_plan.bugs == []


# ---- (b) no recorded scope is a violation, then the item is dropped ---------


def test_item_with_no_files_and_no_named_file_is_flagged() -> None:
    plan = _plan(features=[PlanItem(title="Stand up a contributor journey")])
    violations = grounding_violations(plan, _profile())
    assert [(v.section, v.index, v.title, v.reason) for v in violations] == [
        ("features", 0, "Stand up a contributor journey", NO_SCOPE)
    ]


def test_no_scope_item_is_dropped_after_the_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _json(
        features=[
            {"title": "Add formatMoney helper", "files": ["src/index.ts"]},
            {"title": "Stand up a contributor journey"},
        ]
    )
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **_k: out)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **_k: None)
    decision = run_planning_crew(_manifest(), dry_run=False, api_key="k", profile=_profile())
    assert decision.structured_plan is not None
    assert [i.title for i in decision.structured_plan.features] == ["Add formatMoney helper"]
    assert f'"Stand up a contributor journey" ({NO_SCOPE})' in decision.rationale


# ---- (c) a file named in the text is scope enough ----------------------------


def test_item_naming_a_file_in_its_text_is_not_flagged() -> None:
    plan = _plan(docs=[PlanItem(title="Write the setup guide in docs/setup.md")])
    assert _reasons(plan) == []


def test_scope_on_a_subtask_counts_for_the_parent() -> None:
    by_text = _plan(
        features=[
            PlanItem(
                title="Improve the contributor guide",
                subtasks=[PlanItem(title="Add the docs/setup.md page")],
            )
        ]
    )
    assert _reasons(by_text) == []
    by_files = _plan(
        features=[
            PlanItem(
                title="Improve the contributor guide",
                subtasks=[PlanItem(title="Rewrite the setup page", files=["docs/setup.md"])],
            )
        ]
    )
    assert _reasons(by_files) == []


# ---- (d) the planner version ---------------------------------------------------


def test_planner_version_is_grounding_4() -> None:
    assert PLANNER_VERSION == "grounding-4"
