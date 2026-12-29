"""#419: a plan that says the repo has no tests, README or CI, or is a clean
slate, is checked against what the repo profile shows."""

from __future__ import annotations

from pathlib import Path

from minions.crews.plan_grounding import (
    drop_ungrounded_premises,
    grounding_violations,
    negative_claim_reasons,
    premise_violations,
)
from minions.launch.stage import collect_stage_facts
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding import build_profile
from minions.onboarding.testfiles import is_test_path
from tests.test_plan_grounding import _profile
from tests.test_planning_facts import _manifest

# What the ts-tally Sprint 0 discussion said about a repo that has all three.
CLEAN_SLATE = (
    "No existing tests, no existing README, no existing CI gate — the repo is "
    "starting from a clean slate."
)


def _full() -> object:
    return _profile(has_ci=True, has_tests=True, has_readme=True, languages={"ts": 2})


def test_the_reported_clean_slate_sentence_is_flagged_on_every_count() -> None:
    reasons = negative_claim_reasons(CLEAN_SLATE, _full())  # type: ignore[arg-type]
    assert "says there are no tests, but the repo has test files" in reasons
    assert "says there is no README, but the repo has one" in reasons
    assert "says there is no CI, but the repo has CI workflows" in reasons
    assert "calls the repo empty or a clean slate, but it already has code" in reasons


def test_true_absences_are_not_flagged() -> None:
    bare = _profile(has_ci=False, has_tests=False, has_readme=False, languages={})
    assert negative_claim_reasons(CLEAN_SLATE, bare) == []


def test_unknown_is_never_a_violation() -> None:
    unknown = _profile(has_ci=False, has_tests=None, has_readme=None, languages={})
    assert negative_claim_reasons("There are no tests and no README.", unknown) == []
    assert negative_claim_reasons("No tests.", None) == []


def test_narrower_claims_are_left_alone() -> None:
    full = _full()
    for sentence in (
        "There are no tests for the money parser.",
        "No CI cache is configured for the build step.",
        "The README has no usage example.",
        "No test covers the rounding edge case.",
    ):
        assert negative_claim_reasons(sentence, full) == [], sentence  # type: ignore[arg-type]


def test_empty_repo_wording_variants_are_flagged_only_when_code_exists() -> None:
    full = _full()
    for sentence in (
        "The repo is effectively empty.",
        "This is an empty repository.",
        "We start from a clean slate.",
    ):
        assert negative_claim_reasons(sentence, full), sentence  # type: ignore[arg-type]
    no_code = _profile(languages={}, package_files=[])
    assert negative_claim_reasons("The repo is effectively empty.", no_code) == []


def test_an_item_with_a_false_clean_slate_premise_is_a_violation() -> None:
    plan = StructuredSprintPlan(
        goal="g",
        features=[
            PlanItem(
                title="Set up the library",
                rationale=CLEAN_SLATE,
                acceptance_criteria="Builds.",
            )
        ],
    )
    out = grounding_violations(plan, _full())  # type: ignore[arg-type]
    assert out and "no tests, but the repo has test files" in " ".join(v.reason for v in out)


def test_false_discussion_lines_are_flagged_and_dropped() -> None:
    plan = StructuredSprintPlan(
        goal="g", features=[PlanItem(title="Add formatMoney")], discussion=[CLEAN_SLATE, "Ship it."]
    )
    full = _full()
    assert premise_violations(plan, None, full)  # type: ignore[arg-type]
    cleaned, notes = drop_ungrounded_premises(plan, None, full)  # type: ignore[arg-type]
    assert cleaned.discussion == ["Ship it."]
    assert notes and "removed a discussion line" in notes[0]


def test_the_profile_reads_tests_readme_and_ci_from_the_tree(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/x\n\ngo 1.22\n")
    (tmp_path / "tally.go").write_text("package tally\n")
    (tmp_path / "tally_test.go").write_text("package tally\n")
    (tmp_path / "README.md").write_text("# x\n")
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("name: ci\n")
    prof = build_profile(_manifest(tmp_path))
    assert prof.has_tests is True and prof.has_readme is True and prof.has_ci is True

    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "main.py").write_text("print(1)\n")
    prof2 = build_profile(_manifest(bare))
    assert prof2.has_tests is False and prof2.has_readme is False and prof2.has_ci is False


def test_go_and_python_test_files_are_recognised() -> None:
    assert is_test_path("tally_test.go")
    assert is_test_path("pkg/sub/x_test.py")
    assert is_test_path("src/index.test.ts")
    assert is_test_path("tests/test_a.py")
    assert not is_test_path("src/index.ts")
    assert not is_test_path("src/latest.go")


def test_the_stage_classifier_now_sees_go_tests(tmp_path: Path) -> None:
    (tmp_path / "tally.go").write_text("package tally\n")
    (tmp_path / "tally_test.go").write_text("package tally\n")
    facts = collect_stage_facts(tmp_path, commit_count=6)
    assert facts.has_tests is True
