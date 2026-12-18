"""engineer-learning task 1: reviews become learning for the author's seat."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunStore, PRReviewerAssignment
from minions.learning.reviews import capture_review, counts_toward_themes, themes_of
from minions.learning.store import AgentLearningStore
from minions.scheduled.pr_review_loop import (
    StructuredReview,
    _default_review_builder,
    run_pr_review_loop,
)
from tests.test_pr_review_loop import PROJECTS_DIR, _decision, _FakeGH, _run_record, _save_record


@pytest.mark.parametrize(
    ("text", "themes"),
    [
        ("No test covers the empty-cart edge case.", ["tests"]),
        ("This swallows the exception; handle the timeout.", ["error_handling"]),
        ("The README change is unrelated to the task; split it out.", ["scope", "docs"]),
        ("Rename `do_it`; the name is unclear.", ["naming"]),
        ("This duplicates format_money, which already exists.", ["duplication"]),
        ("Add type hints; mypy flags the new function.", ["types"]),
        ("Validate the redirect URL before using it.", ["security"]),
        ("Looks good to me. Any reason not to ship?", []),
        ("The author kept none of the comments.", []),
    ],
)
def test_themes_are_fixed_keyword_rules(text: str, themes: list[str]) -> None:
    assert themes_of(text) == themes


def test_only_requests_and_actionable_comments_raise_themes() -> None:
    assert counts_toward_themes("request_changes", "x")
    assert counts_toward_themes("comment", "Please add a test for this.")
    assert not counts_toward_themes("comment", "Nice test coverage.")
    assert not counts_toward_themes("approve", "Add a test next time.")


def _reviewer(role: str = "qa_engineer") -> PRReviewerAssignment:
    return PRReviewerAssignment(role=role, agent_id=f"{role}@Demo", display_name="QA Engineer")


def test_capture_is_per_author_seat_and_once_per_review(tmp_path: Path) -> None:
    store = AgentLearningStore(tmp_path / "learning.json")
    rec = _run_record("d1")
    rec.owner_agent_id = "engineer@Demo#1"
    got = capture_review(
        store, record=rec, reviewer=_reviewer(), verdict="request_changes",
        summary="No test covers the empty-cart edge case.",
    )  # fmt: skip
    assert got is not None
    assert got.agent_id == "engineer@Demo#1" and got.role == "engineer"
    assert got.source_type == "review" and got.source_id == f"{rec.pr_url}#qa_engineer#0"
    assert got.kind == "process" and got.themes == ["tests"]
    assert "QA Engineer on" in got.fact and "(request_changes)" in got.fact
    again = capture_review(
        store, record=rec, reviewer=_reviewer(), verdict="request_changes", summary="same"
    )
    assert again is None
    ok = capture_review(
        store, record=rec, reviewer=_reviewer("ttl"), verdict="approve",
        summary="Tests cover the change.",
    )  # fmt: skip
    assert ok is not None and ok.themes == []
    assert len(store.list_by_agent("engineer@Demo#1")) == 2


def test_capture_can_be_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_AGENT_LEARNING_CAPTURE", "0")
    store = AgentLearningStore(tmp_path / "learning.json")
    assert (
        capture_review(
            store,
            record=_run_record("d1"),
            reviewer=_reviewer(),
            verdict="request_changes",
            summary="x",
        )
        is None
    )


def test_the_review_loop_captures_each_review(tmp_path: Path) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    learning = AgentLearningStore(tmp_path / "learning.json")
    d = _decision()
    decisions.save(d)
    _save_record(runs, _run_record(str(d.id), pr_number=21))
    gh = _FakeGH({21: ("success", None)})

    def builder(*args: Any) -> StructuredReview:
        review = _default_review_builder(*args)
        if args[2].role == "qa_engineer":
            return review.model_copy(
                update={"verdict": "request_changes", "summary": "Handle the empty input case."}
            )
        return review

    run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh, review_builder=builder, learning_store=learning,
    )  # fmt: skip
    got = learning.list_by_agent("engineer@Demo")
    assert {r.source_id.split("#")[1] for r in got} == {"ttl", "qa_engineer"}
    qa = next(r for r in got if "#qa_engineer#" in r.source_id)
    assert qa.themes == ["error_handling"]
