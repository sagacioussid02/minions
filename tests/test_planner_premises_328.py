"""#328: the planner's premises are checked, and a proposal's text holds still.

The regression fixture replicates the beta Sprint 23 proposal with neutral
names: an earlier sprint whose PR was closed unmerged is cited as an
"operator-approved Decision Record", the README is said to name a license
it doesn't, and a legitimate CI item mentions a merged PR in passing.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews import planning
from minions.crews.plan_grounding import (
    PlanFacts,
    file_claim_reasons,
    grounding_violations,
    premise_violations,
    sprint_citation_reasons,
)
from minions.crews.planning import PriorSprint, _sprint_context_block, run_planning_crew
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import DoneRef, ProjectProfile, StackFacts
from minions.scheduled.scheduler import ProjectInput, describe_pending, planning_blocker
from minions.scheduled.weekly_planning import recent_approved_sprints, sprint_facts

REPO_ROOT = Path(__file__).resolve().parents[1]
README = "# demo-site\n\n## License\n\nThe license choice is pending operator approval.\n"
FACTS = {21: "not_shipped", 22: "shipped"}


def _facts(readme: str | None = README) -> PlanFacts:
    return PlanFacts(
        sprints=dict(FACTS),  # type: ignore[arg-type]
        read_file=lambda path: readme if path in ("README.md", "README") else None,
    )


def _profile() -> ProjectProfile:
    return ProjectProfile.model_validate(
        {
            "project": "demo-site",
            "source_kind": "github",
            "source_path": "/tmp/demo-site",
            "repo": "acme-labs/demo-site",
            "stack": StackFacts(kinds=["python"], run_hint="python hello.py"),
            "has_ci": False,
            "recently_merged": [DoneRef(number=4, title="Add CONTRIBUTING.md", age_days=2)],
            "github_facts": True,
        }
    )


# The beta proposal, item for item (names neutral).
LICENSE_ITEM = {
    "title": "Ship LICENSE file at repo root",
    "rationale": (
        "Sprint 21 produced an operator-approved Decision Record selecting a license. "
        "Sprint 22 (PR #10) added a License section to README.md in prose."
    ),
    "acceptance_criteria": (
        "A LICENSE file containing the license text approved in the Sprint 21 Decision "
        "Record is merged; no Decision Record is required (approval already on record "
        "from Sprint 21)."
    ),
}
CI_ITEM = {
    "title": "Add the GitHub Actions CI workflow",
    "rationale": (
        "PR #4 put a merge gate in CONTRIBUTING.md; create .github/workflows/ci.yml so it is real."
    ),
    "acceptance_criteria": "Done when .github/workflows/ci.yml runs pytest on every PR.",
}
README_CLAIM_ITEM = {
    "title": "Match the LICENSE to the README",
    "rationale": "README.md says the project uses the MIT license, so add MIT text.",
}
CHANGELOG_ITEM = {"title": "Add CHANGELOG.md for the demo site"}
SPRINT_23 = {
    "goal": "Ship CI and the LICENSE approved in the Sprint 21 decision",
    "tech_debt": [LICENSE_ITEM, README_CLAIM_ITEM],
    "ops": [CI_ITEM],
    "docs": [CHANGELOG_ITEM],
    "risks": ["LICENSE must match the license selected in the Sprint 21 Decision Record"],
    "discussion": [
        "Principal pushed the LICENSE citing the approved Sprint 21 Decision Record.",
        "Engineer raised that every PR bypasses the documented safety net.",
    ],
}


# ---- the checks -------------------------------------------------------------


def test_citing_a_sprint_that_shipped_nothing_is_ungrounded() -> None:
    facts = _facts()
    reasons = sprint_citation_reasons(LICENSE_ITEM["rationale"], facts)
    assert reasons == [
        "cites Sprint 21 as an approval or decision, but its PR was closed without "
        "merging, so nothing from it is on record"
    ]
    # A shipped sprint can be cited; history without authority words passes.
    assert sprint_citation_reasons("Per the Sprint 22 decision, keep the section.", facts) == []
    assert sprint_citation_reasons("Sprint 21's PR was closed unmerged.", facts) == []
    facts.sprints[23] = "pending"
    facts.sprints[19] = "rejected"
    assert "still waiting" in sprint_citation_reasons("Approved in Sprint 23.", facts)[0]
    assert "rejected" in sprint_citation_reasons("As decided in Sprint 19.", facts)[0]


def test_a_file_claim_is_checked_against_the_file() -> None:
    reasons = file_claim_reasons(README_CLAIM_ITEM["rationale"], _facts())
    assert reasons == ['says README.md says "MIT", but it does not']
    # True claims, and files that can't be read, pass.
    assert (
        file_claim_reasons("README.md says the MIT license applies.", _facts("MIT License")) == []
    )
    assert file_claim_reasons("README.md says 'MIT'.", _facts(None)) == []
    assert file_claim_reasons('README.md states "pending operator approval".', _facts()) == []
    assert file_claim_reasons('README.md states "approved: MIT".', _facts())


def test_a_merged_pr_mentioned_in_passing_is_not_planned_work() -> None:
    plan = StructuredSprintPlan.model_validate({"goal": "g", "ops": [CI_ITEM]})
    # The merged PR mentioned in passing draws no ref violation. The only
    # violation is D3 executability: the CI file is the deliverable, and
    # the engineer is forbidden to change it.
    reasons = [v.reason for v in grounding_violations(plan, _profile(), None, _facts())]
    assert reasons == [
        "deliverable is on a path the engineer is forbidden to change: .github/workflows/ci.yml"
    ]
    # Acting on the merged PR itself is still caught.
    redo = StructuredSprintPlan.model_validate(
        {"goal": "g", "ops": [{"title": "Finish PR #4 and merge it"}]}
    )
    assert grounding_violations(redo, _profile(), None, _facts())


def test_premises_around_the_items_are_checked() -> None:
    plan = StructuredSprintPlan.model_validate(SPRINT_23)
    found = premise_violations(plan, _facts())
    assert any(v.startswith("sprint goal: cites Sprint 21") for v in found)
    assert any(v.startswith("risk ") for v in found)
    assert any(v.startswith("discussion ") for v in found)


# ---- (a) the Sprint 23 fixture is stopped before the owner can approve it ------


def _run(monkeypatch: pytest.MonkeyPatch, retry_returns: str | None) -> tuple[Decision, dict]:
    seen: dict[str, Any] = {}

    def retry(**kw: Any) -> str | None:
        seen["violations"] = kw["violations"]
        return retry_returns

    monkeypatch.setattr(
        planning, "_run_debate_planning_pipeline", lambda **_k: json.dumps(SPRINT_23)
    )
    monkeypatch.setattr(planning, "_retry_manager_synthesis", retry)
    decision = run_planning_crew(
        load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        dry_run=False,
        api_key="k",
        profile=_profile(),
        sprint_number=23,
        plan_facts=_facts(),
    )
    return decision, seen


def test_the_sprint_23_premises_never_reach_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    decision, seen = _run(monkeypatch, retry_returns=None)  # the retry changes nothing

    # The retry was told exactly what is false.
    joined = "\n".join(seen["violations"])
    assert "cites Sprint 21 as an approval or decision" in joined
    assert 'says README.md says "MIT", but it does not' in joined

    plan = decision.structured_plan
    assert plan is not None
    titles = [i.title for i in plan.tech_debt + plan.ops + plan.docs]
    # Both premise items are gone, and the CI item is dropped too: under
    # D3 its deliverable is a forbidden path. Only the grounded item is left.
    assert titles == ["Add CHANGELOG.md for the demo site"]
    assert "Sprint 21" not in plan.goal
    assert all("Sprint 21" not in line for line in plan.risks + plan.discussion)
    # The goal cited Sprint 21 too, so it is rebuilt from what is left.
    assert plan.goal == "Add CHANGELOG.md for the demo site"
    text = decision.diff_or_plan or ""
    assert "Sprint 21" not in text
    assert "MIT" not in text
    assert "Dropped 3 ungrounded item(s)" in decision.rationale
    assert "Premises checked:" in decision.rationale


def test_a_fixed_retry_goes_through_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = {
        # The retry's replacement work must itself be executable: the CI
        # item it originally carried is refused under D3, so the fixed plan
        # carries a grounded item instead.
        "goal": "Add a changelog and re-propose a license for approval",
        "ops": [CHANGELOG_ITEM],
        "docs": [
            {
                "title": "Propose a license in README.md",
                "rationale": "Sprint 21 shipped nothing; the owner has not chosen a license.",
            }
        ],
    }
    decision, _ = _run(monkeypatch, retry_returns=json.dumps(fixed))
    assert decision.structured_plan is not None
    assert decision.structured_plan.goal == fixed["goal"]
    assert "Premises checked" not in decision.rationale


# ---- the brief tells the truth about prior sprints -------------------------------


class _Run:
    def __init__(self, pr_url: str | None, pr_state: str | None) -> None:
        self.pr_url = pr_url
        self.pr_state = pr_state


class _Runs:
    def __init__(self, runs: dict[str, _Run]) -> None:
        self.runs = runs

    def get(self, decision_id: str) -> _Run | None:
        return self.runs.get(decision_id)


def _sprint(n: int, status: DecisionStatus, minutes: int = 0) -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary=f"Sprint {n} proposal for Demo",
        rationale="r",
        diff_or_plan="p",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        proposer_display_name="m",
        status=status,
        sprint_number=n,
        created_at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=minutes),
        structured_plan=StructuredSprintPlan(goal="g", docs=[PlanItem(title=f"item {n}")]),
    )


def test_the_brief_says_what_became_of_each_sprint(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "d.json")
    closed, merged, building = (
        _sprint(21, DecisionStatus.EXECUTED),
        _sprint(22, DecisionStatus.EXECUTED),
        _sprint(24, DecisionStatus.EXECUTED),
    )
    for d in (closed, merged, building):
        store.save(d)
    store.save(_sprint(23, DecisionStatus.PENDING))
    store.save(_sprint(20, DecisionStatus.REJECTED))
    store.save(_sprint(19, DecisionStatus.TIMED_OUT))
    runs = _Runs(
        {
            str(closed.id): _Run("https://example.test/pr/9", "closed"),
            str(merged.id): _Run("https://example.test/pr/10", "merged"),
            str(building.id): _Run("https://example.test/pr/11", "open"),
        }
    )
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    prior = recent_approved_sprints(store, manifest, runs=runs)  # type: ignore[arg-type]
    assert [(p.number, p.outcome) for p in prior] == [
        (24, "in_progress"),
        (22, "shipped"),
        (21, "not_shipped"),
    ]
    block = _sprint_context_block(25, recent_sprints=prior)
    assert "- Sprint 21 (NOT shipped: its PR was closed without merging" in block
    assert "- Sprint 22 (shipped: its PR merged): item 22" in block
    assert "never cite it as one" in block
    assert "already approved (done or in progress)" not in block

    assert sprint_facts(store, manifest, runs) == {  # type: ignore[arg-type]
        19: "rejected",
        20: "rejected",
        21: "not_shipped",
        22: "shipped",
        23: "pending",
        24: "in_progress",
    }


def test_old_tuple_sprints_still_render() -> None:
    block = _sprint_context_block(7, recent_sprints=[(6, ["Add CI"])])
    assert "- Sprint 6: Add CI" in block
    assert "- Sprint 6 (" not in block
    assert PriorSprint(6, ["Add CI"]).outcome is None


# ---- (b) a pending proposal's text never changes between reads -------------------


def test_a_resave_never_changes_what_the_owner_reads(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "d.json")
    d = _sprint(23, DecisionStatus.PENDING)
    d.rationale = "Generated by the crew. Dropped 1 ungrounded item(s)."
    store.save(d)
    first = store.get(d.id)

    resaved = Decision.model_validate(d.model_dump(mode="json"))
    resaved.rationale = "A regenerated rationale"
    resaved.summary = "A different summary"
    resaved.diff_or_plan = "different text"
    resaved.notification_error = "smtp down"  # bookkeeping may change
    store.save(resaved)
    second = store.get(d.id)

    assert first is not None and second is not None
    for field in ("rationale", "summary", "diff_or_plan", "structured_plan", "sprint_number"):
        assert getattr(second, field) == getattr(first, field), field
    assert second.notification_error == "smtp down"


def test_an_unnumbered_pending_proposal_still_blocks_planning() -> None:
    assert describe_pending(0) == "a sprint proposal"
    assert describe_pending(23) == "Sprint 23"
    p = ProjectInput(
        tenant_id="t",  # type: ignore[arg-type]
        project="demo",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        pending_proposal_sprint=0,
    )
    assert planning_blocker(p) == "waiting on approval of a sprint proposal"


def test_the_guard_and_scheduler_share_the_pending_rule() -> None:
    import inspect

    from minions.scheduled import scheduler, worker

    rule = scheduler.PENDING_PROPOSAL_SQL
    assert "sprint_number IS NOT NULL" in rule and "OR" in rule
    assert "payload->>'sprint_number'" in rule
    assert "PENDING_PROPOSAL_SQL" in inspect.getsource(worker.pending_sprint_proposal)
    assert "PENDING_PROPOSAL_SQL" in inspect.getsource(scheduler)


def test_a_drop_without_a_goal_premise_narrows_the_goal(monkeypatch: pytest.MonkeyPatch) -> None:
    # A grounded item rides along: under D3 the CI item drops as
    # unexecutable alongside the README-claim item, and a plan with
    # nothing left raises instead of narrowing.
    plan = {"goal": "Ship CI and the README license note", "ops": [CI_ITEM],
            "docs": [README_CLAIM_ITEM, CHANGELOG_ITEM]}  # fmt: skip
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **_k: json.dumps(plan))
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **_k: None)
    decision = run_planning_crew(
        load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        dry_run=False,
        api_key="k",
        profile=_profile(),
        plan_facts=_facts(),
    )
    assert decision.structured_plan is not None
    assert decision.structured_plan.goal.startswith(
        "Ship CI and the README license note (narrowed: 2"
    )
