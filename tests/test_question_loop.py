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

from datetime import UTC, datetime, timedelta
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
    """A store that hands the filer its scoped read, then lets the owner's
    write land before the filer writes — the interleaving Dot reproduced
    against r1's list-mutate-save flow. (The hook sat on list_by_status
    until r3 replaced the per-status reads with one scoped read; the race
    it stages is the same, at the new seam.)"""

    def __init__(self, path: Path, owner_write) -> None:  # noqa: ANN001 — a test double
        super().__init__(path)
        self._owner_write = owner_write
        self._armed = True

    def list_for_decision(self, related_decision_id, asker_role):  # noqa: ANN001, ANN202
        rows = super().list_for_decision(related_decision_id, asker_role)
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


def test_scoped_read_and_conditional_filing_contract(tmp_path: Path) -> None:
    """The store contract under the r3 filer: one scoped read returns the
    decision's records across every status (and no one else's), and the
    conditional filing inserts only while the incident's filed count is
    exactly what the caller read."""
    from minions.questions.ask import ask, blocks_decision

    questions = _store(tmp_path)
    d = _decision()
    _escalate_blocked_run(questions, d, None, "first stop", diagnostic="diag one")
    (q,) = questions.list_all()
    q.status = QuestionStatus.ANSWERED
    q.answer = "Drop it."
    questions.save(q)

    scoped = questions.list_for_decision(d.id, "engineer_guardrail")
    assert [r.id for r in scoped] == [q.id]
    assert questions.list_for_decision(d.id, "product_owner") == []

    def _record(marker: str) -> QuestionRecord:
        return ask(
            project=d.project,
            asker_role="engineer_guardrail",
            asker_agent_id="engineer@sidspace",
            question=f"The engineer was stopped on {d.summary} and opened no PR.",
            context=f"Why it stopped: {marker}",
            why="w",
            default="d",
            blocks=blocks_decision(d.id),
            related_decision_id=d.id,
            escalate="a guardrail blocked the sprint's work",
            authority="owner",
            filed_snapshot={"incident_key": "incident-x", "follow_up": True},
        )

    # The incident already has one filing (q carries a different stamp, so
    # use a fresh key): expected count is what the caller read.
    assert questions.file_guardrail_question(
        _record("one"), incident_key="incident-x", expected_filed=0
    )
    assert not questions.file_guardrail_question(
        _record("two"), incident_key="incident-x", expected_filed=0
    )
    assert questions.file_guardrail_question(
        _record("two"), incident_key="incident-x", expected_filed=1
    )
    assert len(questions.list_all()) == 3

    # A copy the sweep withdrew as a duplicate of a standing row never
    # asked anything: it does not spend the incident's count.
    dup = _record("dup")
    dup.status = QuestionStatus.WITHDRAWN
    dup.withdrawn_reason = "same question as abcd1234"
    questions.save(dup)
    assert questions.file_guardrail_question(
        _record("three"), incident_key="incident-x", expected_filed=2
    )


def test_answer_on_the_follow_up_between_read_and_write_mints_no_third_question(
    tmp_path: Path,
) -> None:
    """Dot r3 fixture 1: after one follow-up, the owner answers the
    follow-up in the gap between the filer's read and its write. The old
    per-status reads could miss the follow-up altogether (read as neither
    answered nor live) and mint a third question; the coherent read plus
    the guarded append leave the answer standing and file nothing."""
    d = _decision()
    seed = _store(tmp_path)
    _escalate_blocked_run(seed, d, None, "first stop", diagnostic="diag one")
    (first,) = seed.list_all()
    first.status = QuestionStatus.ANSWERED
    first.answer = "Can you explain the first problem?"
    seed.save(first)
    _escalate_blocked_run(seed, d, None, "first stop", diagnostic="diag one")
    assert len(seed.list_all()) == 2  # the follow-up stands

    def owner_answers_follow_up(store: QuestionStore) -> None:
        follow_up = next(q for q in store.list_all() if q.id != first.id)
        follow_up.status = QuestionStatus.ANSWERED
        follow_up.answer = "Drop it."
        follow_up.answered_by = "operator"
        store.save(follow_up)

    questions = _OwnerWritesMidFlight(tmp_path / "questions.json", owner_answers_follow_up)
    _escalate_blocked_run(questions, d, None, "third stop", diagnostic="diag three")

    rows = questions.list_all()
    assert len(rows) == 2
    follow_up = next(q for q in rows if q.id != first.id)
    assert follow_up.status == QuestionStatus.ANSWERED
    assert follow_up.answer == "Drop it."


def test_a_competing_filing_between_read_and_insert_refuses_a_second_follow_up(
    tmp_path: Path,
) -> None:
    """Dot r3 fixture 1, second arm: a competing pass files the incident's
    follow-up after this filer's read but before its insert. The
    conditional insert re-counts atomically and refuses, so the incident
    still has exactly one follow-up."""
    from minions.questions.ask import ask, blocks_decision
    from minions.scheduled.execute_approved import (
        _guardrail_cause_key,
        _guardrail_incident_key,
        _guardrail_plan_fingerprint,
    )

    d = _decision()
    seed = _store(tmp_path)
    _escalate_blocked_run(seed, d, None, "first stop", diagnostic="diag one")
    (first,) = seed.list_all()
    first.status = QuestionStatus.ANSWERED
    first.answer = "Can you explain the first problem?"
    seed.save(first)

    incident = _guardrail_incident_key(
        d, _guardrail_plan_fingerprint(d), _guardrail_cause_key("first stop", "diag one")
    )

    class _CompetingFiler(QuestionStore):
        def __init__(self, path: Path) -> None:
            super().__init__(path)
            self._armed = True

        def list_for_decision(self, related_decision_id, asker_role):  # noqa: ANN001, ANN202
            rows = super().list_for_decision(related_decision_id, asker_role)
            if self._armed:
                self._armed = False
                rival = ask(
                    project=d.project,
                    asker_role="engineer_guardrail",
                    asker_agent_id="engineer@sidspace",
                    question=(
                        f"The engineer was stopped on {d.summary} and opened no PR. "
                        "Edit the plan so the claim holds, or tell the crew to drop it."
                    ),
                    context="Why it stopped: the competing pass was here first",
                    why="w",
                    default="d",
                    blocks=blocks_decision(d.id),
                    related_decision_id=d.id,
                    escalate="a guardrail blocked the sprint's work",
                    authority="owner",
                    filed_snapshot={"incident_key": incident, "follow_up": True},
                )
                assert self.file_guardrail_question(rival, incident_key=incident, expected_filed=1)
            return rows

    questions = _CompetingFiler(tmp_path / "questions.json")
    _escalate_blocked_run(questions, d, None, "first stop", diagnostic="diag three")

    rows = questions.list_all()
    assert len(rows) == 2
    follow_ups = [q for q in rows if (q.filed_snapshot or {}).get("follow_up")]
    assert len(follow_ups) == 1
    assert "competing pass" in (follow_ups[0].context or "")
    assert all("diag three" not in (q.context or "") for q in rows)


def test_sibling_task_b_asks_after_task_a_is_exhausted(tmp_path: Path) -> None:
    """Dot r3 fixture 2: two tasks in one decision stopped by the same
    guardrail for the same stated reason are two incidents. Task A earns
    its ask and its one follow-up; task B — never asked — must still get
    its first question, keyed on its own task identity."""
    from minions.models.task import Task

    def _task(title: str) -> Task:
        return Task(
            decision_id=d.id,
            project="sidspace",
            category="feature",
            title=title,
            description="do the thing",
            owner_role="engineer",
        )

    questions = _store(tmp_path)
    d = _decision()
    task_a, task_b = _task("Commit the example env file"), _task("Commit the CI env file")
    diag = "project: sidspace; reason: claim check failed; rejected paths: .env.example"

    # Task A: ask, answer, follow-up, answer — the incident is exhausted.
    _escalate_blocked_run(questions, d, task_a, "claim check failed", diagnostic=diag)
    (qa,) = questions.list_all()
    assert (qa.filed_snapshot or {}).get("task_id") == str(task_a.id)
    qa.status = QuestionStatus.ANSWERED
    qa.answer = "Can you explain the first problem?"
    questions.save(qa)
    _escalate_blocked_run(questions, d, task_a, "claim check failed", diagnostic=diag)
    rows = questions.list_all()
    assert len(rows) == 2
    follow_up = next(r for r in rows if r.id != qa.id)
    follow_up.status = QuestionStatus.ANSWERED
    follow_up.answer = "Drop it."
    questions.save(follow_up)
    _escalate_blocked_run(questions, d, task_a, "claim check failed", diagnostic=diag)
    assert len(questions.list_all()) == 2

    # Task B, same decision, same reason, same rejected path: a first
    # question of its own — not a follow-up, not suppressed.
    _escalate_blocked_run(questions, d, task_b, "claim check failed", diagnostic=diag)
    rows = questions.list_all()
    assert len(rows) == 3
    qb = next(r for r in rows if (r.filed_snapshot or {}).get("task_id") == str(task_b.id))
    assert (qb.filed_snapshot or {}).get("follow_up") is False
    assert (qb.filed_snapshot or {}).get("incident_key") != (qa.filed_snapshot or {}).get(
        "incident_key"
    )


def _sweep_rows(rows: list[QuestionRecord], at: datetime) -> dict:
    from minions.questions.sweep import LiveQuestion, run_question_sweep

    stored = {q.id: q for q in rows}
    run_question_sweep(
        [LiveQuestion("t", q) for q in rows],
        now=at,
        save=lambda r: stored.__setitem__(r.id, r.model_copy(deep=True)),
        pr_state=lambda _u: None,
        decision_state=lambda _d: None,
        send=lambda _t, _s, _b: None,
    )
    return stored


def _guardrail_row(decision_id, incident: str | None, created: datetime) -> QuestionRecord:  # noqa: ANN001
    return QuestionRecord(
        project="sidspace",
        asker_role="engineer_guardrail",
        asker_agent_id="engineer@sidspace",
        target_role="operator",
        question=(
            "The engineer was stopped on Crew initiative: Commit a documented "
            ".env.example file and opened no PR. Edit the plan so the claim "
            "holds, or tell the crew to drop it."
        ),
        status=QuestionStatus.ASKED,
        authority="owner",
        related_decision_id=decision_id,
        asked_at=created,
        decide_at=created + timedelta(days=4),
        created_at=created,
        filed_snapshot={"incident_key": incident} if incident else None,
    )


def test_sweep_never_withdraws_one_incident_as_a_duplicate_of_another(tmp_path: Path) -> None:
    """Dot r3 fixture 3: the sweep's identical-text normalization must not
    withdraw two questions the filer stamped as distinct incidents (two
    tasks, one decision, one question text) as duplicates of each other —
    while a true copy of the SAME incident still dedupes, and unstamped
    legacy pairs still dedupe as before."""
    from datetime import timedelta
    from uuid import uuid4

    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    decision_id = uuid4()

    distinct = [
        _guardrail_row(decision_id, "incident-a", now - timedelta(hours=2)),
        _guardrail_row(decision_id, "incident-b", now - timedelta(hours=1)),
    ]
    stored = _sweep_rows(distinct, now)
    assert all(q.status == QuestionStatus.ASKED for q in stored.values())

    same = [
        _guardrail_row(decision_id, "incident-a", now - timedelta(hours=2)),
        _guardrail_row(decision_id, "incident-a", now - timedelta(hours=1)),
    ]
    stored = _sweep_rows(same, now)
    assert sorted(q.status for q in stored.values()) == [
        QuestionStatus.ASKED,
        QuestionStatus.WITHDRAWN,
    ]
    withdrawn = next(q for q in stored.values() if q.status == QuestionStatus.WITHDRAWN)
    assert "same question as" in (withdrawn.withdrawn_reason or "")

    legacy = [
        _guardrail_row(decision_id, None, now - timedelta(hours=2)),
        _guardrail_row(decision_id, None, now - timedelta(hours=1)),
    ]
    stored = _sweep_rows(legacy, now)
    assert sorted(q.status for q in stored.values()) == [
        QuestionStatus.ASKED,
        QuestionStatus.WITHDRAWN,
    ]


def test_a_stale_sweep_save_preserves_the_snooze_file_store(tmp_path: Path) -> None:
    """Dot r3 fixture 4 (file store): the sweep transitions a question
    ESCALATED -> ASKED from a snapshot taken before the owner snoozed it.
    The whole-record save must keep the stored row's snooze — and a later
    settled save must still settle the row (no resurrection)."""
    questions = _store(tmp_path)
    d = _decision()
    _escalate_blocked_run(questions, d, None, "first stop", diagnostic="diag one")
    (q,) = questions.list_all()
    stale = questions.get(q.id)
    assert stale is not None

    snooze_at = datetime(2027, 1, 1, tzinfo=UTC)
    fresh = questions.get(q.id)
    assert fresh is not None
    fresh.snoozed_until = snooze_at
    questions.save(fresh)

    stale.status = QuestionStatus.ASKED  # the sweep's adoption, from the stale snapshot
    questions.save(stale)
    after = questions.get(q.id)
    assert after is not None
    assert after.status == QuestionStatus.ASKED
    assert after.snoozed_until == snooze_at

    settled = questions.get(q.id)
    assert settled is not None
    settled.status = QuestionStatus.ANSWERED
    settled.answer = "Drop it."
    questions.save(settled)
    final = questions.get(q.id)
    assert final is not None and final.status == QuestionStatus.ANSWERED


class _AnswerLandsInsideAppend(QuestionStore):
    """Dot r6 probe 1: a second store instance on the same file answers
    the question from inside the first store's append write — the
    interleaving that lost the answer on r5's unlocked whole-file
    read-modify-write, regardless of the write's atomic replacement."""

    def __init__(self, path: Path, owner_write) -> None:  # noqa: ANN001 — a test double
        super().__init__(path)
        self._owner_write = owner_write
        self._armed = True

    def _save_all(self, data) -> None:  # noqa: ANN001
        if self._armed:
            self._armed = False
            self._owner_write()
        super()._save_all(data)


def test_an_answer_landing_inside_an_append_is_never_lost(tmp_path: Path) -> None:
    """The append's whole-file write must not carry its stale snapshot of
    the row over an answer that landed while the write was in flight:
    the answer stands, the row is answered, and the appended context
    stands too."""
    d = _decision()
    seed = _store(tmp_path)
    _escalate_blocked_run(seed, d, None, "first stop", diagnostic="diag one")
    (q0,) = seed.list_all()

    other = _store(tmp_path)  # a second instance on the same file

    def owner_answers() -> None:
        q = other.get(q0.id)
        assert q is not None
        q.status = QuestionStatus.ANSWERED
        q.answer = "do not proceed"
        q.answered_by = "operator"
        other.save(q)

    questions = _AnswerLandsInsideAppend(tmp_path / "questions.json", owner_answers)
    assert questions.append_context_if_live(
        q0.id, "diag two", related_decision_id=d.id, asker_role="engineer_guardrail"
    )
    after = questions.get(q0.id)
    assert after is not None
    assert after.status == QuestionStatus.ANSWERED
    assert after.answer == "do not proceed"
    assert "diag two" in (after.context or "")


def test_a_stale_whole_record_save_never_reverts_an_answer(tmp_path: Path) -> None:
    """Dot r6: status/answer CAS on stale whole-record updates. A writer
    holding a snapshot from before the owner's answer must not revert
    the answer when its own unrelated change is saved back whole."""
    questions = _store(tmp_path)
    d = _decision()
    _escalate_blocked_run(questions, d, None, "first stop", diagnostic="diag one")
    (q,) = questions.list_all()
    stale = questions.get(q.id)
    assert stale is not None

    fresh = questions.get(q.id)
    assert fresh is not None
    fresh.status = QuestionStatus.ANSWERED
    fresh.answer = "do not proceed"
    fresh.answered_by = "operator"
    questions.save(fresh)

    # The stale snapshot moves an unrelated field (the sweep's adoption
    # is the standing example) and is saved back whole.
    stale.status = QuestionStatus.ASKED
    questions.save(stale)
    after = questions.get(q.id)
    assert after is not None
    assert after.status == QuestionStatus.ANSWERED
    assert after.answer == "do not proceed"


def test_conditional_filing_refuses_a_second_live_incident(tmp_path: Path) -> None:
    """Dot r6 probe 2: the conditional filing counted only its own
    incident, so a filer working from a stale read (expected_filed=0 for
    a NEW incident) inserted a second live question next to a standing
    one. The store re-checks the decision-wide live guard in the same
    write: while a different incident's question is live for the
    decision, a new incident files nothing."""
    from minions.models.question import LIVE_STATUSES
    from minions.questions.ask import ask, blocks_decision

    questions = _store(tmp_path)
    d = _decision()

    def _record(incident: str) -> QuestionRecord:
        return ask(
            project=d.project,
            asker_role="engineer_guardrail",
            asker_agent_id="engineer@sidspace",
            question=f"The engineer was stopped on {d.summary} and opened no PR.",
            context="Why it stopped: a block",
            why="w",
            default="d",
            blocks=blocks_decision(d.id),
            related_decision_id=d.id,
            escalate="a guardrail blocked the sprint's work",
            authority="owner",
            filed_snapshot={"incident_key": incident, "follow_up": False},
        )

    assert questions.file_guardrail_question(
        _record("incident-a"), incident_key="incident-a", expected_filed=0
    )
    # A stale-read filer for a different incident: its own incident count
    # is still 0, but incident A's question is live for this decision.
    assert not questions.file_guardrail_question(
        _record("incident-b"), incident_key="incident-b", expected_filed=0
    )
    live = [
        q
        for q in questions.list_for_decision(d.id, "engineer_guardrail")
        if q.status in LIVE_STATUSES
    ]
    assert len(live) == 1

    # Once A's question is answered, B's first filing is a normal ask.
    (a,) = questions.list_all()
    a.status = QuestionStatus.ANSWERED
    a.answer = "Drop it."
    questions.save(a)
    assert questions.file_guardrail_question(
        _record("incident-b"), incident_key="incident-b", expected_filed=0
    )


def test_cause_key_keeps_distinct_claim_failures_apart() -> None:
    """Dot r6 probe 3: the old key split the diagnostic on '; ' and kept
    only the first 'reason:' fragment, so two claim failures whose
    reasons differ after an embedded '; ' collapsed to one incident and
    the second block was never asked about."""
    from minions.scheduled.execute_approved import _guardrail_cause_key

    a = "claim check failed twice; no PR opened: claim A missing"
    b = "claim check failed twice; no PR opened: claim B missing"
    assert _guardrail_cause_key(a, f"reason: {a}") != _guardrail_cause_key(b, f"reason: {b}")

    fa = "claim check failed twice; no PR opened: [claim-1] the README example is missing"
    fb = "claim check failed twice; no PR opened: [claim-1] the CI workflow is missing"
    diag_a = (
        f"project: sidspace; decision: x; task: t; reason: {fa}; "
        "claims: [claim-1] the README example is missing; rejected paths: .env.example"
    )
    diag_b = (
        f"project: sidspace; decision: x; task: t; reason: {fb}; "
        "claims: [claim-1] the CI workflow is missing; rejected paths: .env.example"
    )
    assert _guardrail_cause_key(fa, diag_a) != _guardrail_cause_key(fb, diag_b)


def test_cause_key_ignores_gate_output_timing() -> None:
    """Dot r6 probe 4: a preflight reason embeds the gate output, whose
    timings change on every run. Keying on the raw reason made every
    pass a brand-new incident, so the follow-up bound never bit and the
    owner was asked again and again about the same block."""
    from minions.scheduled.execute_approved import _guardrail_cause_key

    def reason(timing: str) -> str:
        return (
            "preflight failed on step 'tests' after 3 correction attempts"
            " — operator action required\n\nCommand: pytest -q\n"
            "Gate output:\nFAILED tests/test_x.py::test_y - assert 1 == 2\n"
            f"1 failed, 3 passed in {timing}"
        )

    def diag(r: str) -> str:
        return (
            f"project: p; decision: d; task: t (1); reason: {r}; "
            "claims: unavailable — no claim violation was recorded for this run; "
            "rejected paths: unavailable — no rejected path was recorded for this run"
        )

    assert _guardrail_cause_key(reason("0.10s"), diag(reason("0.10s"))) == _guardrail_cause_key(
        reason("0.20s"), diag(reason("0.20s"))
    )
    # The no-diagnostic fallback normalizes the same way.
    assert _guardrail_cause_key(reason("0.10s"), None) == _guardrail_cause_key(
        reason("0.20s"), None
    )
    # A different failing step is still a different cause.
    other = reason("0.10s").replace("step 'tests'", "step 'lint'")
    assert _guardrail_cause_key(other, diag(other)) != _guardrail_cause_key(
        reason("0.10s"), diag(reason("0.10s"))
    )
    # And a different rejected path is still a different cause.
    env = "project: sidspace; reason: claim check failed; rejected paths: .env.example"
    ci = "project: sidspace; reason: claim check failed; rejected paths: .github/workflows/ci.yml"
    assert _guardrail_cause_key("claim check failed", env) != _guardrail_cause_key(
        "claim check failed", ci
    )


def test_cause_key_keeps_distinct_failing_tests_apart() -> None:
    """Dot r7 probe: r6 cut the cause text at 'Gate output:', so two
    blocks whose gate output names DIFFERENT failing tests — same step,
    same command, same exit shape — collapsed into one incident, and an
    answered incident A silently suppressed the materially changed B.
    The failing-test identities in the gate output are the cause; the
    timings around them are not."""
    from minions.scheduled.execute_approved import _guardrail_cause_key

    def reason(failed_lines: str, timing: str) -> str:
        return (
            "preflight failed on step 'tests' after 2 correction attempts"
            " — operator action required\n\nCommand: pytest -q\n"
            f"Gate output:\n{failed_lines}\n3 passed in {timing}"
        )

    alpha = reason("FAILED tests/test_a.py::test_alpha - assert 1 == 2", "0.10s")
    beta = reason("FAILED tests/test_b.py::test_beta - assert 3 == 4", "0.10s")
    assert _guardrail_cause_key(alpha, None) != _guardrail_cause_key(beta, None)

    # The same failing test at a different timing is still the same block.
    alpha_later = reason("FAILED tests/test_a.py::test_alpha - assert 1 == 2", "0.20s")
    assert _guardrail_cause_key(alpha, None) == _guardrail_cause_key(alpha_later, None)

    # A second failing test joining the first is a changed failure too,
    # and the order the summary lists them in is not identity.
    both = reason(
        "FAILED tests/test_a.py::test_alpha - assert 1 == 2\n"
        "FAILED tests/test_b.py::test_beta - assert 3 == 4",
        "0.10s",
    )
    both_reordered = reason(
        "FAILED tests/test_b.py::test_beta - assert 3 == 4\n"
        "FAILED tests/test_a.py::test_alpha - assert 1 == 2",
        "0.30s",
    )
    assert _guardrail_cause_key(both, None) != _guardrail_cause_key(alpha, None)
    assert _guardrail_cause_key(both, None) == _guardrail_cause_key(both_reordered, None)

    # The diagnostic path: the tail also rides in the diagnostic's own
    # 'preflight output' field, and the identities are read from there.
    def diag(r: str, tail: str) -> str:
        return (
            f"project: p; decision: d; task: t (1); reason: {r}; "
            "claims: unavailable — no claim violation was recorded for this run; "
            "rejected paths: unavailable — no rejected path was recorded for this run; "
            "preflight step: tests; preflight command: pytest -q; "
            f"preflight output: {tail}"
        )

    tail_a = "FAILED tests/test_a.py::test_alpha - assert 1 == 2\n1 failed, 3 passed in 0.10s"
    tail_b = "FAILED tests/test_b.py::test_beta - assert 3 == 4\n1 failed, 3 passed in 0.10s"
    assert _guardrail_cause_key(alpha, diag(alpha, tail_a)) != _guardrail_cause_key(
        beta, diag(beta, tail_b)
    )
    assert _guardrail_cause_key(alpha, diag(alpha, tail_a)) == _guardrail_cause_key(
        alpha_later, diag(alpha_later, tail_a.replace("0.10s", "0.20s"))
    )

    # No parseable failing-test evidence (output unavailable): the stable
    # step/command fallback still separates steps and ignores timings.
    bare = (
        "preflight failed on step 'tests' after 2 correction attempts"
        " — operator action required\n\nCommand: pytest -q\n"
        "Gate output:\nunavailable — no output was captured for this step"
    )
    bare_diag = diag(bare, "unavailable — no output was captured for this step")
    other_step = bare.replace("step 'tests'", "step 'lint'")
    assert _guardrail_cause_key(bare, bare_diag) != _guardrail_cause_key(
        other_step, diag(other_step, "unavailable — no output was captured for this step")
    )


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
