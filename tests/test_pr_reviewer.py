"""Minimal smoke for the LLM-driven PR reviewer.

Three cases: stub fallback when api_key=None, parse-failure path, and
role-to-tier mapping. LLM dispatch itself is exercised live during
operator validation, not in unit tests.
"""

from __future__ import annotations

from datetime import UTC, datetime

from minions.crews.engineer_runs_store import EngineerRunRecord, PRReviewerAssignment
from minions.crews.pr_reviewer import (
    _ROLE_TO_CREW_ROLE,
    _parse_loose,
    find_unverifiable_claims,
    run_pr_review,
)
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.roles import Role
from minions.scheduled.pr_review_loop import StructuredReview


def _decision() -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="x",
        rationale="y",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        status=DecisionStatus.EXECUTED,
    )


def _record() -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id="00000000-0000-4000-8000-000000000001",
        project="Demo",
        completed_at=datetime.now(tz=UTC),
        pr_url="https://x/p/1",
        pr_number=1,
        pr_state="open",
        branch_name="minions/eng/x",
    )


def _reviewer(role: str = "ttl") -> PRReviewerAssignment:
    return PRReviewerAssignment(
        role=role,
        agent_id=f"{role}@Demo",
        display_name=role.upper(),
    )


def test_stub_fallback_when_no_api_key() -> None:
    review = run_pr_review(
        role="ttl",
        decision=_decision(),
        record=_record(),
        reviewer=_reviewer(),
        pr_files=[],
        prior_comments=[],
        ci_conclusion="success",
        ci_details_url=None,
        api_key=None,
    )
    # Stub path produces the legacy "acceptable shape" approve.
    assert review.role == "ttl"
    assert review.verdict in ("approve", "comment", "request_changes")
    assert "acceptable shape" in review.summary.lower() or review.verdict in (
        "comment",
        "request_changes",
    )


def test_role_to_crew_role_mapping() -> None:
    assert _ROLE_TO_CREW_ROLE["ttl"] == Role.TTL
    assert _ROLE_TO_CREW_ROLE["qa_engineer"] == Role.QA_ENGINEER
    assert _ROLE_TO_CREW_ROLE["security_champion"] == Role.SECURITY_CHAMPION


def test_parse_loose_handles_fenced_json() -> None:
    text = (
        "Here is my review:\n\n"
        "```json\n"
        '{"role":"ttl","verdict":"request_changes",'
        '"summary":"Missing tests for src/x.py","body":"## TTL\\nplease add tests"}'
        "\n```"
    )
    review = _parse_loose(text, role="ttl")
    assert isinstance(review, StructuredReview)
    assert review.verdict == "request_changes"
    assert "Missing tests" in review.summary


def test_parse_loose_handles_bare_json() -> None:
    text = (
        '{"role":"qa_engineer","verdict":"comment","summary":"checks unknown",'
        '"body":"will revisit"}'
    )
    review = _parse_loose(text, role="qa_engineer")
    assert isinstance(review, StructuredReview)
    assert review.verdict == "comment"


def test_parse_loose_returns_none_on_garbage() -> None:
    assert _parse_loose("just prose, no json here", role="ttl") is None
    assert _parse_loose("```json\n{bad json}\n```", role="ttl") is None


# ---------------------------------------------------------------------------
# Issue #234: claim check against repo ground truth. The fixture mirrors
# demo-site PR #3, whose README claimed a CONTRIBUTING.md, a LICENSE,
# npm commands and CI that did not exist — and was approved anyway.
# ---------------------------------------------------------------------------


def _readme_pr() -> list[dict]:
    patch = (
        "@@ -1,2 +1,12 @@\n"
        " # demo-site\n"
        "+See [Contributing](CONTRIBUTING.md) and the [license](LICENSE).\n"
        "+Run `npm install` and then `npm test` to get started.\n"
        "+Setup details live in `docs/setup.md`.\n"
    )
    return [
        {
            "filename": "README.md",
            "status": "modified",
            "additions": 3,
            "deletions": 0,
            "patch": patch,
        }
    ]


def test_claim_check_flags_every_false_claim() -> None:
    violations = find_unverifiable_claims(_readme_pr(), ["README.md"])
    joined = " ".join(violations)
    assert "CONTRIBUTING.md" in joined
    assert "LICENSE" in joined
    assert "package.json" in joined
    assert "docs/setup.md" in joined


def test_claim_check_passes_when_claims_are_true() -> None:
    repo = ["README.md", "CONTRIBUTING.md", "LICENSE", "package.json", "docs/setup.md"]
    assert find_unverifiable_claims(_readme_pr(), repo) == []


def test_claim_check_counts_files_the_pr_itself_adds() -> None:
    pr = _readme_pr() + [
        {
            "filename": "CONTRIBUTING.md",
            "status": "added",
            "additions": 5,
            "deletions": 0,
            "patch": "@@ -0,0 +1,5 @@\n+# Contributing\n",
        }
    ]
    violations = find_unverifiable_claims(pr, ["README.md"])
    assert not any("CONTRIBUTING.md" in v for v in violations)


def test_review_requests_changes_on_false_claims() -> None:
    # Stub path (api_key=None) approves a CI-green PR; the claim guard
    # must still turn that into request_changes citing the claims.
    review = run_pr_review(
        role="ttl",
        decision=_decision(),
        record=_record(),
        reviewer=_reviewer(),
        pr_files=_readme_pr(),
        prior_comments=[],
        ci_conclusion="success",
        ci_details_url=None,
        api_key=None,
        repo_files=["README.md"],
    )
    assert review.verdict == "request_changes"
    assert "CONTRIBUTING.md" in review.summary


def test_review_approves_when_claims_check_out() -> None:
    repo = ["README.md", "CONTRIBUTING.md", "LICENSE", "package.json", "docs/setup.md"]
    review = run_pr_review(
        role="ttl",
        decision=_decision(),
        record=_record(),
        reviewer=_reviewer(),
        pr_files=_readme_pr(),
        prior_comments=[],
        ci_conclusion="success",
        ci_details_url=None,
        api_key=None,
        repo_files=repo,
    )
    assert review.verdict == "approve"


def test_review_without_repo_tree_keeps_legacy_behavior() -> None:
    review = run_pr_review(
        role="ttl",
        decision=_decision(),
        record=_record(),
        reviewer=_reviewer(),
        pr_files=_readme_pr(),
        prior_comments=[],
        ci_conclusion="success",
        ci_details_url=None,
        api_key=None,
        repo_files=None,
    )
    assert review.verdict == "approve"


# ---------------------------------------------------------------------------
# Dec 25: ts-tally's API_SURFACE.md named `dist/index.js` and `dist/index.d.ts`.
# Both come from `tsc`; dist/ is git-ignored, so they can never be in the tree.
# The claim check refused the PR twice and no PR opened.
# ---------------------------------------------------------------------------


def _doc_pr(*lines: str, name: str = "API_SURFACE.md") -> list[dict]:
    patch = "@@ -0,0 +1,3 @@\n" + "".join(f"+{line}\n" for line in lines)
    return [{"filename": name, "status": "added", "additions": len(lines), "patch": patch}]


TS_REPO = ["package.json", "tsconfig.json", "src/index.ts", "src/split.ts", "README.md"]


def test_build_output_named_in_docs_is_not_a_false_claim() -> None:
    pr = _doc_pr("Entry: `dist/index.js`, types in `dist/index.d.ts`.")
    assert find_unverifiable_claims(pr, TS_REPO) == []


def test_typescript_sources_count_under_their_compiled_name() -> None:
    pr = _doc_pr("See [the entry](src/index.js) and `src/split.js`.")
    assert find_unverifiable_claims(pr, TS_REPO) == []


def test_build_output_still_needs_something_that_builds_it() -> None:
    pr = _doc_pr("Entry: `dist/index.js`.")
    assert find_unverifiable_claims(pr, ["README.md", "index.html"]) != []


def test_a_tracked_output_dir_is_checked_like_any_other() -> None:
    pr = _doc_pr("Entry: `dist/missing.js`.")
    assert find_unverifiable_claims(pr, [*TS_REPO, "dist/index.js"]) != []


def test_a_missing_source_is_still_flagged() -> None:
    pr = _doc_pr("Helpers live in `src/helpers.js`.")
    assert find_unverifiable_claims(pr, TS_REPO) != []
