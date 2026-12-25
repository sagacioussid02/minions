"""work-orders-plan-gate task 3 (D3): the plan-time executability gate.

An item is refused by ``grounding_violations`` — unconditionally, no
injected lookup — when its deliverable is on a path the engineer is
forbidden to change, when it asks for a sign-off as the deliverable, or
when it is pure verification recording no scope.
"""

from __future__ import annotations

from minions.crews.plan_grounding import grounding_violations
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import DoneRef, IssueRef, ProjectProfile, StackFacts

FORBIDDEN_CI = (
    "deliverable is on a path the engineer is forbidden to change: .github/workflows/ci.yml"
)
PURE_VERIFICATION = "pure verification with nothing to change (names no file, records no scope)"
NO_SCOPE = "records no planned scope (files) and names no file it changes"


def _profile() -> ProjectProfile:
    base: dict[str, object] = {
        "project": "ts-tally",
        "source_kind": "github",
        "source_path": "/tmp/ts-tally",
        "repo": "acme-labs/ts-tally",
        "stack": StackFacts(
            kinds=["node"],
            run_hint="npm test",
            manifests_absent=["requirements.txt"],
        ),
        "has_ci": False,
        "open_issues": [IssueRef(number=9, title="Add a changelog")],
        "recently_closed": [DoneRef(number=1, title="Add a CONTRIBUTING.md", age_days=2)],
        "recently_merged": [DoneRef(number=4, title="Add CONTRIBUTING.md", age_days=2)],
        "github_facts": True,
    }
    return ProjectProfile.model_validate(base)


def _plan(*items: PlanItem, section: str = "features") -> StructuredSprintPlan:
    return StructuredSprintPlan.model_validate(
        {"goal": "g", section: [i.model_dump() for i in items]}
    )


def _reasons(item: PlanItem) -> list[str]:
    violations = grounding_violations(_plan(item), _profile())
    assert all((v.section, v.index, v.title) == ("features", 0, item.title) for v in violations)
    return [v.reason for v in violations]


def _executability(reasons: list[str]) -> list[str]:
    return [
        r for r in reasons if r.startswith("deliverable is") or r.startswith("pure verification")
    ]


# ---- forbidden path ----------------------------------------------------------


def test_ci_item_with_workflow_file_is_refused() -> None:
    item = PlanItem(title="Add baseline CI pipeline", files=[".github/workflows/ci.yml"])
    assert _reasons(item) == [FORBIDDEN_CI]


def test_ci_item_with_path_only_in_acceptance_text_is_refused() -> None:
    item = PlanItem(
        title="Add baseline CI pipeline",
        acceptance_criteria="Done when .github/workflows/ci.yml runs the test suite",
    )
    assert FORBIDDEN_CI in _reasons(item)


def test_pin_go_in_ci_workflow_is_refused() -> None:
    item = PlanItem(title="Pin Go 1.22 in CI", files=[".github/workflows/build.yml"])
    assert _reasons(item) == [
        "deliverable is on a path the engineer is forbidden to change: .github/workflows/build.yml"
    ]


def test_forbidden_path_on_a_subtask_is_keyed_on_the_parent() -> None:
    item = PlanItem(
        title="Set up the project automation",
        files=["src/index.ts"],
        subtasks=[PlanItem(title="Add the workflow", files=[".github/workflows/ci.yml"])],
    )
    assert _reasons(item) == [FORBIDDEN_CI]


# ---- sign-off deliverable -----------------------------------------------------


def test_decision_record_item_is_refused() -> None:
    item = PlanItem(
        title="Decide and record formatMoney output format contract "
        "(Decision Record before implementation)"
    )
    # No files recorded and no file named: the D4 completeness rule fires too.
    assert _reasons(item) == ["deliverable is a sign-off, not a change: decision record", NO_SCOPE]


def test_sign_off_in_acceptance_criteria_is_refused() -> None:
    item = PlanItem(
        title="Agree the export format",
        files=["src/index.ts"],
        acceptance_criteria="Operator approval before implementation",
    )
    assert _reasons(item) == ["deliverable is a sign-off, not a change: operator approval"]


def test_a_decision_record_only_referenced_in_acceptance_is_not_refused() -> None:
    # The #328 LICENSE item: the deliverable is a file; the Decision Record
    # is only referenced (and explicitly not required).
    item = PlanItem(
        title="Ship LICENSE file at repo root",
        rationale=(
            "Sprint 21 produced an operator-approved Decision Record selecting a license. "
            "Sprint 22 (PR #10) added a License section to README.md in prose."
        ),
        acceptance_criteria=(
            "A LICENSE file containing the license text approved in the Sprint 21 Decision "
            "Record is merged; no Decision Record is required (approval already on record "
            "from Sprint 21)."
        ),
    )
    assert _executability(_reasons(item)) == []


def test_a_decision_record_recorded_in_acceptance_is_refused() -> None:
    item = PlanItem(
        title="Settle the format contract",
        files=["src/index.ts"],
        acceptance_criteria="Done when a Decision Record is recorded for the format contract",
    )
    assert _reasons(item) == ["deliverable is a sign-off, not a change: decision record"]


def test_a_decision_record_created_in_acceptance_is_refused() -> None:
    item = PlanItem(
        title="Settle the format contract",
        files=["src/index.ts"],
        acceptance_criteria="Done when the team creates a decision record for the format",
    )
    assert _reasons(item) == ["deliverable is a sign-off, not a change: decision record"]


# ---- pure verification ---------------------------------------------------------


def test_confirm_tsc_passes_is_refused() -> None:
    item = PlanItem(title="Confirm tsc passes")
    assert _reasons(item) == [PURE_VERIFICATION, NO_SCOPE]


def test_verify_branch_protection_is_refused() -> None:
    item = PlanItem(title="Verify branch protection")
    assert _reasons(item) == [PURE_VERIFICATION, NO_SCOPE]


def test_reverify_with_no_scope_is_refused() -> None:
    item = PlanItem(title="Re-verify the release checklist")
    assert _reasons(item) == [PURE_VERIFICATION, NO_SCOPE]


# ---- passes ---------------------------------------------------------------------


def test_audit_that_names_its_file_passes() -> None:
    item = PlanItem(
        title="Audit API surface in src/index.ts and fix drift",
        files=["src/index.ts"],
    )
    assert _executability(_reasons(item)) == []


def test_feature_mentioning_ci_in_passing_passes() -> None:
    item = PlanItem(
        title="Add formatMoney; CI will run the new tests",
        files=["src/index.ts"],
    )
    assert _executability(_reasons(item)) == []


def test_normal_feature_item_has_no_violations_at_all() -> None:
    item = PlanItem(
        title="Add formatMoney helper for cent values",
        rationale="Settling needs a single money formatter",
        acceptance_criteria="formatMoney renders negative amounts in parentheses",
        files=["src/index.ts"],
        adds_symbols=["formatMoney"],
    )
    assert _reasons(item) == []
