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
from minions.questions.store_factory import QuestionStoreLike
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
        who,
        f"Target:  {q.target_role} — could not resolve, escalated to you",
        "",
        f"Question: {q.question}",
    ]
    if q.why:
        body_lines += [f"Why: {q.why}"]
    if q.default_answer:
        body_lines += [f"If you don't answer: {q.default_answer}"]
    if q.context:
        body_lines += ["", "Context:", q.context]
    if q.related_pr_url:
        body_lines += ["", f"Related PR: {q.related_pr_url}"]
    if reason:
        body_lines += ["", f"Escalation reason: {reason}"]

    notifier.notify_text(
        subject=f"[minions/{q.project}] {who}: {q.question[:60]}",
        body="\n".join(body_lines),
    )
    return q
