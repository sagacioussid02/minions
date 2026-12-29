"""Question Record service — submit, answer, escalate.

Matches `approval/service.py` in spirit:
  * `submit_question`: persist as OPEN. No notifier hit by default — Questions
    are intra-org first; only escalation notifies the operator.
  * `answer_question`: another role (or the operator) responds; transitions to
    ANSWERED.
  * `escalate_question`: target role couldn't answer; bumps to operator via
    `notifier.notify_text`. Transitions to ESCALATED.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from minions.models.question import QuestionRecord, QuestionStatus
from minions.notify.base import Notifier
from minions.questions.attribution import asker_line
from minions.questions.floor_waiver import FLOOR_WAIVER, parse_floor_waiver_answer
from minions.questions.sprint_review import SPRINT_REVIEW, parse_sprint_review_answer
from minions.questions.store_factory import QuestionStoreLike
from minions.questions.sweep import question_block
from minions.questions.view import (
    approval_currency_reason,
    capture_approval_revision,
    capture_filed_snapshot,
)


def submit_question(
    question: QuestionRecord,
    *,
    store: QuestionStoreLike,
) -> QuestionRecord:
    """Persist a new question as OPEN.

    PR 5 task 4: filing freezes the as-filed snapshot and stores the PR
    reference as (repo, number) — the payload carries references, not
    copied facts.
    """
    question.status = QuestionStatus.OPEN
    capture_filed_snapshot(question)
    store.save(question)
    return question


def answer_question(
    question_id: UUID | str,
    *,
    store: QuestionStoreLike,
    answer: str,
    answered_by: str,
    runs: object | None = None,
) -> QuestionRecord:
    """Mark a question ANSWERED with the given response.

    Settling captures the approval revision (task 4): the facts as they
    stand at this moment, frozen. Execution later binds to that
    revision; if an approval-time fact changes, the guard re-asks.
    """
    q = store.get(question_id)
    if q is None:
        raise KeyError(question_id)
    now = datetime.now(UTC)
    if q.status is QuestionStatus.DECIDED:
        # The owner overrides the crew's decision (question-deadlines D5b).
        q.overridden_decision = q.decision or q.answer
        q.overridden_at = now
    elif q.status is QuestionStatus.DROPPED:
        q.reopened_at = now
    q.status = QuestionStatus.ANSWERED
    q.answer = answer
    q.answered_by = answered_by
    q.answered_at = now
    q.approval_stale_reason = None
    capture_approval_revision(q, runs=runs)  # type: ignore[arg-type]
    if q.kind == SPRINT_REVIEW:
        # Delivery-floor D5: a sprint_review answer is parsed ONCE, here
        # where it is recorded, into the pinned shape task 7's learning
        # supersede reads — per-order thumbs keyed by task id plus the
        # look-into text — replacing the standard approval revision.
        # Parsing never raises on an owner answer.
        orders = (q.filed_snapshot or {}).get("orders") or []
        q.approval_revision = parse_sprint_review_answer(answer, orders)
    if q.kind == FLOOR_WAIVER:
        # Delivery-floor D3: a floor_waiver answer is parsed ONCE, here
        # where it is recorded, into the pinned explicit-choice shape
        # the floor computation reads — {"choice", "reason"} — replacing
        # the standard approval revision. Free text alone never waives:
        # only an answer starting with the explicit Waive option parses
        # to a waiver. Parsing never raises on an owner answer.
        q.approval_revision = parse_floor_waiver_answer(answer)
    store.save(q)
    return q


def guard_settled_questions(
    questions: list[QuestionRecord],
    *,
    store: QuestionStoreLike,
    runs: object | None = None,
    decisions: object | None = None,
) -> list[QuestionRecord]:
    """The execution guard (PR 5 task 4): settled questions whose
    approval-time facts changed are re-asked, not executed on.

    Returns the questions that are still safe to act on. A re-asked
    question goes back to OPEN with ``approval_stale_reason`` recorded —
    its answer stays on the record as history, but nothing may execute
    on it until it is settled again against current facts.
    """
    safe: list[QuestionRecord] = []
    for q in questions:
        reason = approval_currency_reason(q, runs=runs, decisions=decisions)  # type: ignore[arg-type]
        if reason is None:
            safe.append(q)
            continue
        q.status = QuestionStatus.OPEN
        q.approval_stale_reason = reason
        q.approval_revision = None  # the stale approval authorizes nothing
        store.save(q)
    return safe


def escalate_question(
    question_id: UUID | str,
    *,
    store: QuestionStoreLike,
    notifier: Notifier,
    reason: str | None = None,
) -> QuestionRecord:
    """Bump a question to the operator. Updates state + fires the notifier."""
    q = store.get(question_id)
    if q is None:
        raise KeyError(question_id)
    q.status = QuestionStatus.ESCALATED
    q.escalated_at = datetime.now(UTC)
    q.escalation_reason = reason
    store.save(q)

    who = asker_line(q)
    body_lines = [
        f"Project: {q.project}",
        f"Target:  {q.target_role} — could not resolve, escalated to you",
    ]
    if reason:
        body_lines.append(f"Escalation reason: {reason}")
    # The same compact block the sweep digest uses: a quick read, one
    # "If you don't answer" line, ids only in the Answer command.
    body_lines += question_block(q)

    notifier.notify_text(
        subject=f"[minions/{q.project}] {who}: {q.question[:60]}",
        body="\n".join(body_lines),
    )
    return q
