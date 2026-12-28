"""Repair B (#749 ruling authorization): Dot's Dec 28 retest on 6b736dd,
as fail-first acceptance tests, plus the positive scoped cases.

1. An effectful ruling (close, another_round, merge) whose escalation
   pinned NO head must not act on the current head. Only an exact equal
   pinned head authorizes an effect; no pin is denied with a receipt,
   and an independent hold stays.
2. A question for ANOTHER project is never mutated: a default answer is
   not handed to the Product Owner, nothing is re-asked, routed or
   cleared, and the run keeps its escalation and hold with a denied
   receipt. The same-scope default delegation still works.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from minions.models.question import QuestionStatus
from tests.test_rulings_a3c import _GH, _apply, _question, _scoped_question, _setup

# ---- 1. no pinned head --------------------------------------------------------


def test_scoped_close_without_a_pinned_head_does_not_close(tmp_path: Path) -> None:
    q = _scoped_question("close")
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head=None, owner_must_merge=True)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and gh.comments == []
    assert out[0].status == "waiting"
    assert "fresh scoped question" in out[0].reason
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.pr_state == "open"
    assert after.owner_must_merge is True  # independent hold kept
    own = [r for r in after.ruling_receipts if r.question_id == str(q.id)]
    assert len(own) == 1 and own[0].result == "denied" and own[0].head is None


def test_another_round_without_a_pinned_head_does_not_reset(tmp_path: Path) -> None:
    q = _scoped_question("another_round")
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head=None)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting"
    assert gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.followup_attempts == 2 and after.review_round == 3
    assert after.rounds_granted_by_crew == 0


def test_merge_without_a_pinned_head_does_not_merge(tmp_path: Path) -> None:
    q = _scoped_question("merge")
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head=None, owner_must_merge=True)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.merged == [] and gh.comments == []
    assert out[0].status != "applied"
    after = runs.get(rec.decision_id)
    assert after is not None and after.owner_must_merge is True


def test_scoped_close_at_the_equal_pinned_head_closes(tmp_path: Path) -> None:
    q = _scoped_question("close")
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "applied" and gh.closed == [5]


# ---- 2. a question for another project ---------------------------------------

DEFAULT = "Leave it to the Product Owner."


def _foreign_answered(answer: str, **kw: Any) -> Any:
    return _question(
        QuestionStatus.ANSWERED,
        project="otherproj",
        answer=answer,
        default_answer=DEFAULT,
        **kw,
    )


def test_foreign_default_answer_is_not_handed_to_the_po(tmp_path: Path) -> None:
    q = _foreign_answered(DEFAULT)
    runs, questions, rec = _setup(tmp_path, q, owner_must_merge=True)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None
    assert back.status is QuestionStatus.ANSWERED  # untouched
    assert back.authority == q.authority
    assert back.decide_at == q.decide_at
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id == str(q.id)  # not cleared
    assert after.owner_must_merge is True


def test_foreign_close_answer_is_denied_without_touching_the_question(tmp_path: Path) -> None:
    q = _foreign_answered("Close it.")
    runs, questions, rec = _setup(tmp_path, q, owner_must_merge=True)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and gh.comments == []
    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ANSWERED
    assert back.recommendation == q.recommendation
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id == str(q.id)
    assert after.owner_must_merge is True
    own = [r for r in after.ruling_receipts if r.question_id == str(q.id)]
    assert len(own) == 1 and own[0].result == "denied"


def test_same_scope_default_answer_is_still_handed_to_the_po(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer=DEFAULT, default_answer=DEFAULT)
    runs, questions, _rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None
    assert back.status is QuestionStatus.ASKED and back.authority == "po"


def test_same_project_default_answer_for_another_pr_is_not_handed_to_the_po(
    tmp_path: Path,
) -> None:
    q = _question(
        QuestionStatus.ANSWERED,
        answer=DEFAULT,
        default_answer=DEFAULT,
        related_pr_repo="duetclaude/wordtally",
        related_pr_number=9,
    )
    runs, questions, _rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "reasked"
    back = questions.get(q.id)
    assert back is not None and back.authority == "owner"
