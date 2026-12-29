"""Typed projections stay neutral, bounded, and cannot replace history."""

from datetime import UTC, datetime

import pytest

from minions.questions.answer_episode import (
    AnswerCommand,
    AnswerRefusedError,
    Episode,
    accept_turn,
)
from minions.questions.answer_projection import (
    assert_projection,
    initial_marker,
    project_acceptance,
)
from tests.test_owner_answer_episode import authority, binding

NOW = datetime(2026, 12, 29, tzinfo=UTC)


def root():
    b = binding()
    e = Episode(binding=b)
    q = {
        "status": "asked",
        "question": "Release planning?",
        "filed_snapshot": {"decision_id": str(b.target.target_id)},
        "context": "original",
        "owner_answer_episode": initial_marker(b),
        "approval_stale_reason": "previous facts stale",
    }
    return b, e, q


def advance(b, e, q, *, choice="answer", text="yes", kind="answer"):
    actor = authority(b)
    c = AnswerCommand(
        binding=b,
        expected_version=e.version,
        expected_revision=e.revision,
        kind=kind,
        choice=choice,
        text=text,
    )
    new, turn = accept_turn(e, c, actor, now=NOW)
    return new, turn, project_acceptance(q, e, new)


def test_projection_keeps_exact_typed_history_and_neutral_legacy_text():
    b, e, q = root()
    e1, turn1, q1 = advance(b, e, q)
    assert turn1.text == "yes" and e1.current_choice == "answer"
    assert q1["status"] == "answered" and q1["answer"] is None
    assert q1["answered_by"] is None and q1["approval_revision"] is None
    assert q1["approval_stale_reason"] is None
    assert q1["context"] == "original" and q1["filed_snapshot"] == q["filed_snapshot"]
    assert_projection(q1, e1)
    e2, _, q2 = advance(b, e1, q1, kind="context", choice=None, text="only if green")
    assert e2.current_choice is None and q2["approval_stale_reason"]
    assert q2["owner_answer_episode"]["revision"] == e2.revision
    e3, _, q3 = advance(b, e2, q2, choice="release_now", text="")
    assert e3.current_choice == "release_now"
    assert q3["answer"] is None and q3["approval_stale_reason"] is None
    assert e3.turns[0] == turn1


@pytest.mark.parametrize(
    "updates",
    [
        {"owner_answer_episode": None},
        {"owner_answer_episode": {"version": 0}},
        {"answer": "yes"},
        {"status": "open"},
        {"answered_by": "operator"},
        {"approval_revision": {"choice": "release"}},
    ],
)
def test_stale_projection_refuses_without_reconstructing(updates):
    b, e, q = root()
    e1, _, q1 = advance(b, e, q)
    q1.update(updates)
    with pytest.raises(AnswerRefusedError):
        assert_projection(q1, e1)


def test_legacy_answer_never_backfills_and_non_next_projection_refuses():
    b, e, q = root()
    with pytest.raises(AnswerRefusedError):
        assert_projection({**q, "answer": "yes"}, e)
    with pytest.raises(AnswerRefusedError):
        project_acceptance(q, e, e)
    b2 = binding()
    with pytest.raises(AnswerRefusedError):
        assert_projection(q, Episode(binding=b2))


def test_projection_boolean_version_is_not_integer():
    b, e, q = root()
    e1, _, q1 = advance(b, e, q)
    q1["owner_answer_episode"]["version"] = True
    with pytest.raises(AnswerRefusedError):
        assert_projection(q1, e1)
