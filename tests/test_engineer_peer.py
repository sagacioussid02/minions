"""engineer-loop task 3: the peer pass and design questions to the PE."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunStore, PRReviewerAssignment
from minions.engineer.peer import PEER_ROLE, peer_seat
from minions.models.question import QuestionStatus
from minions.questions.store import QuestionStore
from minions.scheduled.pr_review_loop import (
    StructuredReview,
    _advance_review_status,
    _default_review_builder,
    _default_reviewers,
    run_pr_review_loop,
)
from minions.settings.model import TeamSettings
from minions.settings.store import SettingsStore
from tests.test_engineer_loop import GOOD, GREEN, _VerifyGH
from tests.test_pr_review_loop import PROJECTS_DIR, _decision, _FakeGH, _run_record, _save_record
from tests.test_settings_merge_paths import CREW, FOUNDER

TEAM2 = TeamSettings(
    preset="lean", engineers=2, manager=False, security=False, ui_healthchecker=False
)


def test_the_peer_is_the_next_engineer_seat() -> None:
    assert peer_seat("Demo", 2, "engineer@Demo") == "engineer@Demo#1"
    assert peer_seat("Demo", 2, "engineer@Demo#1") == "engineer@Demo"
    assert peer_seat("Demo", 3, None) == "engineer@Demo#1"
    assert peer_seat("Demo", 1, "engineer@Demo") is None


def test_the_peer_counts_only_in_on_mode() -> None:
    d = _decision()
    peers = lambda mode: [r for r in _default_reviewers(d, TEAM2, mode=mode) if r.role == PEER_ROLE]  # noqa: E731
    assert peers("off") == []
    assert peers("shadow")[0].advisory is True
    assert peers("on")[0].advisory is False
    assert [r for r in _default_reviewers(d, None, mode="on") if r.role == PEER_ROLE] == []
    one = TEAM2.model_copy(update={"engineers": 1})
    assert [r for r in _default_reviewers(d, one, mode="on") if r.role == PEER_ROLE] == []


def test_an_advisory_request_for_changes_does_not_block() -> None:
    rec = _run_record("d1")
    rec.reviewers = [
        PRReviewerAssignment(role="ttl", agent_id="a", display_name="A", status="approved"),
        PRReviewerAssignment(
            role=PEER_ROLE,
            agent_id="b",
            display_name="B",
            status="changes_requested",
            advisory=True,
        ),
    ]
    _advance_review_status(rec)
    assert rec.review_status == "crew_approved"
    rec.reviewers[1].advisory = False
    _advance_review_status(rec)
    assert rec.review_status == "changes_requested"


QUESTION = "Should the loop live in the scheduler or in its own worker?"


def _asking_builder(*args: Any) -> StructuredReview:
    review = _default_review_builder(*args)
    if args[2].role == "qa_engineer":
        return review.model_copy(update={"design_question": QUESTION})
    return review


def _setup(
    tmp_path: Path,
) -> tuple[DecisionStore, EngineerRunStore, QuestionStore, SettingsStore, str]:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    questions = QuestionStore(tmp_path / "questions.json")
    d = _decision()
    decisions.save(d)
    _save_record(runs, _run_record(str(d.id), pr_number=21))
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(FOUNDER, "Demo", CREW, by="owner", expected_version=0)
    return decisions, runs, questions, settings, str(d.id)


@pytest.fixture(autouse=True)
def _founder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)


def _sweep(stores: tuple[Any, ...], gh: _FakeGH, answerer: Any = None) -> None:
    decisions, runs, questions, settings, _ = stores
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh, settings_store=settings,
        review_builder=_asking_builder, questions_store=questions, design_answerer=answerer,
    )  # fmt: skip


def test_a_design_question_holds_the_pr_until_the_pe_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINIONS_ENGINEER_LOOP", "on")
    stores = _setup(tmp_path)
    _, runs, questions, _, did = stores
    gh = _VerifyGH(GOOD, GREEN, body="Tests pass.")

    _sweep(stores, gh)  # no PE answer yet
    rec = runs.get(did)
    assert rec is not None and len(rec.design_question_ids) == 1
    q = questions.get(rec.design_question_ids[0])
    assert q is not None and q.target_role == "principal_engineer"
    assert q.blocks == f"pr:{rec.pr_url}" and q.default_answer
    assert q.asker_agent_id.startswith("qa_engineer")
    assert gh.merge_calls == []

    _sweep(stores, gh, answerer=lambda *_: "Keep it in the scheduler; a worker is not needed yet.")
    q = questions.get(rec.design_question_ids[0])
    assert q is not None and q.status is QuestionStatus.ANSWERED
    assert q.answered_by == "principal_engineer@Demo"
    assert any("design question" in b for _n, b in gh.comments)
    assert gh.merge_calls == [21]


def test_in_shadow_the_question_is_asked_and_holds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MINIONS_ENGINEER_LOOP", raising=False)
    stores = _setup(tmp_path)
    _, runs, questions, _, did = stores
    gh = _FakeGH({21: ("success", None)})
    _sweep(stores, gh)
    rec = runs.get(did)
    assert rec is not None
    q = questions.get(rec.design_question_ids[0])
    assert q is not None and q.blocks == "nothing"
    assert gh.merge_calls == [21]
