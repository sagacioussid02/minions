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
ASKED question files nothing, (b) filing is per incident (plan revision +
block cause): an answered incident earns at most one follow-up, a changed
plan or a different block is a new incident and asks, and a legacy
(unstamped) answer suppresses only the exact evidence it already answered.

Round 2 (#833 r2, Dot's HOLD) adds: (c) the context append is atomic — an
owner write landing between the filer's list and its write (an answer, a
snooze) is never reverted by the filer's stale snapshot.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord, QuestionStatus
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


def test_answered_incident_gets_one_follow_up_then_no_more(tmp_path: Path) -> None:
    """An answer is not read as a release (applying answers is #779's work):
    the same incident, still blocked, may be asked ONCE more as a follow-up
    — and never a third time for that incident key."""
    questions = _store(tmp_path)
    d = _decision()

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    (q,) = questions.list_all()
    assert (q.filed_snapshot or {}).get("plan_fingerprint")
    assert (q.filed_snapshot or {}).get("incident_key")

    # The owner answers with a clarification, not a resolution.
    q.status = QuestionStatus.ANSWERED
    q.answer = "Can you explain the first problem?"
    questions.save(q)

    # The block is still there: one follow-up, stamped as such.
    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    rows = questions.list_all()
    assert len(rows) == 2
    follow_up = next(r for r in rows if r.id != q.id)
    assert (follow_up.filed_snapshot or {}).get("follow_up") is True
    assert (follow_up.filed_snapshot or {}).get("incident_key") == (q.filed_snapshot or {}).get(
        "incident_key"
    )

    # While the follow-up stands, passes only add context.
    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 2

    # Even answered, the incident has had its two asks: no third question.
    follow_up.status = QuestionStatus.ANSWERED
    follow_up.answer = "Drop it."
    questions.save(follow_up)
    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 2


def test_a_decided_follow_up_also_closes_the_incident(tmp_path: Path) -> None:
    """The follow-up bound counts every settled follow-up, not just
    answered ones: a follow-up the crew decided after the owner stayed
    silent has still been asked, so no third question is filed."""
    questions = _store(tmp_path)
    d = _decision()

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    (q,) = questions.list_all()
    q.status = QuestionStatus.ANSWERED
    q.answer = "Drop it."
    questions.save(q)

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    rows = questions.list_all()
    assert len(rows) == 2
    follow_up = next(r for r in rows if r.id != q.id)
    follow_up.status = QuestionStatus.DECIDED
    follow_up.decision = "proceed on the default"
    questions.save(follow_up)

    _escalate_blocked_run(questions, d, None, "guardrail stopped the run")
    assert len(questions.list_all()) == 2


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


def test_legacy_hint_breaks_on_a_new_diagnostic(tmp_path: Path) -> None:
    """Dot r2 (a): a legacy same-title plan whose body changed materially
    AND whose block reports a different diagnostic must ask again — the
    summary substring is a one-time dedupe hint for the exact evidence
    already answered, never proof of an unchanged plan."""
    questions = _store(tmp_path)
    d = _decision()
    diag_env = "project: sidspace; reason: claim check failed; rejected paths: .env.example"
    _escalate_blocked_run(questions, d, None, "claim check failed", diagnostic=diag_env)
    (q,) = questions.list_all()
    q.filed_snapshot = None  # legacy row, filed before stamps existed
    q.status = QuestionStatus.ANSWERED
    q.answer = "Open the PR for .env.example."
    questions.save(q)

    # The same evidence again: the hint holds, nothing new is filed.
    _escalate_blocked_run(questions, d, None, "claim check failed", diagnostic=diag_env)
    assert len(questions.list_all()) == 1

    # A materially changed body with a different diagnostic is new
    # evidence: the hint does not cover it and the crew asks.
    changed = d.model_copy(update={"diff_or_plan": "a materially different plan body"})
    diag_ci = (
        "project: sidspace; reason: claim check failed; rejected paths: .github/workflows/ci.yml"
    )
    _escalate_blocked_run(questions, changed, None, "claim check failed", diagnostic=diag_ci)
    assert len(questions.list_all()) == 2


def test_a_different_block_on_the_same_plan_is_a_new_incident(tmp_path: Path) -> None:
    """Dot r2 (b): the owner answered a clarification on the first block;
    a different protected-path block on the same plan must not be
    suppressed by that answer — it is a different incident."""
    questions = _store(tmp_path)
    d = _decision()
    diag_env = "project: sidspace; reason: claim check failed; rejected paths: .env.example"
    _escalate_blocked_run(questions, d, None, "claim check failed", diagnostic=diag_env)
    (first,) = questions.list_all()
    first.status = QuestionStatus.ANSWERED
    first.answer = "Can you explain the first problem?"
    questions.save(first)

    diag_ci = (
        "project: sidspace; reason: claim check failed; rejected paths: .github/workflows/ci.yml"
    )
    _escalate_blocked_run(questions, d, None, "claim check failed", diagnostic=diag_ci)
    rows = questions.list_all()
    assert len(rows) == 2
    second = next(r for r in rows if r.id != first.id)
    assert (second.filed_snapshot or {}).get("incident_key") != (first.filed_snapshot or {}).get(
        "incident_key"
    )
    assert (second.filed_snapshot or {}).get("follow_up") is False


class _OwnerWritesMidFlight(QuestionStore):
    """A store that hands the filer its listing, then lets the owner's
    write land before the filer writes — the interleaving Dot reproduced
    against r1's list-mutate-save flow."""

    def __init__(self, path: Path, owner_write) -> None:  # noqa: ANN001 — a test double
        super().__init__(path)
        self._owner_write = owner_write
        self._armed = True

    def list_by_status(self, status: QuestionStatus) -> list[QuestionRecord]:
        rows = super().list_by_status(status)
        if self._armed and rows:
            self._armed = False
            self._owner_write(self)
        return rows


def test_an_answer_landing_mid_flight_is_never_reverted(tmp_path: Path) -> None:
    """Dot r2 blocker 1: the owner answers 'Drop it.' after the filer has
    listed the standing question but before it appends new context. The
    answer, the status and the record stand; no successor is filed."""
    d = _decision()
    seed = _store(tmp_path)
    _escalate_blocked_run(seed, d, None, "first stop", diagnostic="diag one")

    def owner_answers(store: QuestionStore) -> None:
        (q,) = store.list_all()
        q.status = QuestionStatus.ANSWERED
        q.answer = "Drop it."
        q.answered_by = "operator"
        store.save(q)

    questions = _OwnerWritesMidFlight(tmp_path / "questions.json", owner_answers)
    _escalate_blocked_run(questions, d, None, "second stop", diagnostic="diag two")

    (q,) = questions.list_all()
    assert q.status == QuestionStatus.ANSWERED
    assert q.answer == "Drop it."


def test_a_snooze_landing_mid_flight_survives_the_append(tmp_path: Path) -> None:
    """Dot r2 blocker 1, second arm: the owner snoozes the standing
    question mid-flight; the filer's context append lands on the current
    row and the snooze is still there afterwards."""
    d = _decision()
    seed = _store(tmp_path)
    _escalate_blocked_run(seed, d, None, "first stop", diagnostic="diag one")
    (q0,) = seed.list_all()
    q0.status = QuestionStatus.ASKED  # the sweep adopted it
    seed.save(q0)

    snooze_at = datetime(2027, 1, 1, tzinfo=UTC)

    def owner_snoozes(store: QuestionStore) -> None:
        (q,) = store.list_all()
        q.snoozed_until = snooze_at
        store.save(q)

    questions = _OwnerWritesMidFlight(tmp_path / "questions.json", owner_snoozes)
    _escalate_blocked_run(questions, d, None, "second stop", diagnostic="diag two")

    (q,) = questions.list_all()
    assert q.status == QuestionStatus.ASKED
    assert q.snoozed_until == snooze_at
    assert "diag two" in (q.context or "")


def test_append_context_if_live_guards_identity_and_state(tmp_path: Path) -> None:
    """The store contract under the filer: the append lands only on the
    addressed, still-live, still-unanswered row, and touches nothing but
    context."""
    questions = _store(tmp_path)
    d = _decision()
    _escalate_blocked_run(questions, d, None, "first stop", diagnostic="diag one")
    (q,) = questions.list_all()

    # Wrong decision: refused, nothing changes.
    from uuid import uuid4

    assert not questions.append_context_if_live(
        q.id, "nope", related_decision_id=uuid4(), asker_role="engineer_guardrail"
    )
    assert "nope" not in (questions.get(q.id).context or "")  # type: ignore[union-attr]

    # Right identity on the live row: lands, and only context moves.
    assert questions.append_context_if_live(
        q.id, "diag two", related_decision_id=d.id, asker_role="engineer_guardrail"
    )
    after = questions.get(q.id)
    assert after is not None and "diag two" in (after.context or "")
    assert after.status == q.status and after.question == q.question

    # Once answered, the append refuses and the answer stands.
    after.status = QuestionStatus.ANSWERED
    after.answer = "Drop it."
    questions.save(after)
    assert not questions.append_context_if_live(
        q.id, "diag three", related_decision_id=d.id, asker_role="engineer_guardrail"
    )
    final = questions.get(q.id)
    assert final is not None and final.answer == "Drop it."
    assert "diag three" not in (final.context or "")
