"""Regression tests for the looping owner question (sidspace, Dec 31).

One approved decision ("Crew initiative: Commit a documented .env.example
file") re-blocked on every execution pass and minted a fresh owner question
each time — 18 rows in production. Three defects compounded:

1. The filer's dedupe only looked at ESCALATED questions, but the question
   sweep promotes ESCALATED -> ASKED within minutes, so the dedupe went
   blind and the next pass filed again.
2. Answers had no effect on filing: an answered guardrail question did not
   stop a successor being minted 21 minutes later.
3. (Web side, covered in web/scripts/question-overlay-test.cjs) "Not now"
   hid the question only in sessionStorage, so it resurfaced every session.

These tests pin the filer side: (a) a second blocked pass with a standing
ASKED question files nothing, (b) an answered guardrail question suppresses
re-filing while the plan is unchanged and re-files after a plan change.
"""

from __future__ import annotations

from pathlib import Path

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionStatus
from minions.questions.store import QuestionStore
from minions.scheduled.execute_approved import _escalate_blocked_run


def _decision(summary: str = "Crew initiative: Commit a documented .env.example file") -> Decision:
    return Decision(
        project="sidspace",
        type=DecisionType.FEATURE,
        summary=summary,
        rationale="r",
        diff_or_plan="plan body",
        proposer_role="manager",
        proposer_agent_id="manager@sidspace",
        status=DecisionStatus.APPROVED,
    )


def _store(tmp_path: Path) -> QuestionStore:
    return QuestionStore(tmp_path / "questions.json")


def test_second_blocked_pass_with_standing_asked_question_files_nothing(tmp_path: Path) -> None:
    questions = _store(tmp_path)
    d = _decision()

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    (q,) = questions.list_all()
    assert q.status == QuestionStatus.ESCALATED

    # The sweep adopts the question within minutes: ESCALATED -> ASKED.
    q.status = QuestionStatus.ASKED
    questions.save(q)

    # The next execution pass blocks again on the same decision. The old
    # dedupe (ESCALATED only) saw nothing and filed a duplicate.
    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 1


def test_second_blocked_pass_with_standing_open_question_files_nothing(tmp_path: Path) -> None:
    questions = _store(tmp_path)
    d = _decision()

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    (q,) = questions.list_all()
    q.status = QuestionStatus.OPEN
    questions.save(q)

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 1


def test_answered_guardrail_question_suppresses_refiling_while_plan_unchanged(
    tmp_path: Path,
) -> None:
    questions = _store(tmp_path)
    d = _decision()

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    (q,) = questions.list_all()
    assert (q.filed_snapshot or {}).get("plan_fingerprint")

    # The owner answers; the sweep later withdraws/settles the row. Either
    # way the answered record stands and the plan has not changed.
    q.status = QuestionStatus.ANSWERED
    q.answer = "Drop it."
    questions.save(q)

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 1


def test_answered_guardrail_question_refiles_after_plan_change(tmp_path: Path) -> None:
    questions = _store(tmp_path)
    d = _decision()

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    (q,) = questions.list_all()
    q.status = QuestionStatus.ANSWERED
    q.answer = "Drop it."
    questions.save(q)

    changed = d.model_copy(update={"diff_or_plan": "a materially different plan"})
    _escalate_blocked_run(questions, changed, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 2

    # A changed summary is likewise a different plan: settle the re-filed
    # question too, then a summary change must be allowed to ask again.
    for q in questions.list_all():
        if q.status != QuestionStatus.ANSWERED:
            q.status = QuestionStatus.ANSWERED
            q.answer = "Drop it."
            questions.save(q)

    changed_summary = d.model_copy(
        update={"summary": "Crew initiative: Commit a documented .env.example file, revised"}
    )
    _escalate_blocked_run(questions, changed_summary, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 3


def test_legacy_answered_question_without_stamp_still_suppresses(tmp_path: Path) -> None:
    """Rows filed before the fingerprint stamp existed carry no stamp; the
    question text quotes the plan's summary verbatim, so an unchanged
    summary still suppresses (the production sidspace row is one of these).
    A changed summary is a different plan and may ask again."""
    questions = _store(tmp_path)
    d = _decision()

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    (q,) = questions.list_all()
    q.filed_snapshot = None  # as filed before the stamp existed
    q.status = QuestionStatus.ANSWERED
    q.answer = "Drop it."
    questions.save(q)

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 1

    changed = d.model_copy(update={"summary": "Crew initiative: something else entirely"})
    _escalate_blocked_run(questions, changed, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 2
