"""Higher authority, telling the owner, learning (openspec question-deadlines D5, D5b)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions import answer_question
from minions.questions.judgment import CTO, DA, JUDGE, PO, JudgmentDeps, Turn, run_judgment
from minions.questions.outcomes import planning_notes
from minions.questions.store import QuestionStore
from minions.questions.sweep import LiveQuestion, run_question_sweep

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
H = timedelta(hours=1)


def _q(text: str = "Which onboarding flow ships first?", **kw: Any) -> QuestionRecord:
    fields: dict[str, Any] = {
        "project": "demo-site",
        "asker_role": "product_owner",
        "asker_agent_id": "product_owner@demo-site",
        "target_role": "operator",
        "question": text,
        "status": QuestionStatus.ASKED,
        "authority": "po",
        "asked_at": NOW - 96 * H,
        "decide_at": NOW,
        "judgment_queued_at": NOW,
        "created_at": NOW - 100 * H,
    }
    fields.update(kw)
    return QuestionRecord.model_validate(fields)


def proposal(decision: str = "Ship the email flow first.", risk: str = "low") -> str:
    return json.dumps({
        "decision": decision, "rationale": "smallest step", "follow_ups": ["Plan SSO later"],
        "risk": risk, "risk_reason": "reversible",
    })  # fmt: skip


def challenge(verdict: str = "support") -> str:
    return json.dumps(
        {"objections": ["SSO users"], "verdict": verdict, "strongest_objection": "SSO users"}
    )


def ruling(risk: str = "low", answered: bool = True, verdict: str = "decide") -> str:
    return json.dumps({
        "risk": risk, "risk_reason": "rubric", "objections_answered": answered,
        "verdict": verdict, "reason": "fits",
    })  # fmt: skip


def cto(step: str = "", **kw: Any) -> str:
    body = {
        "step": step, "rationale": "unblocks the work", "follow_ups": ["Flag it"],
        "options": ["Email only", "SSO only"], "pick": "Email only", "costs": "1 day vs 1 week",
    }  # fmt: skip
    body.update(kw)
    return json.dumps(body)


class Seats:
    def __init__(self, **replies: list[str]) -> None:
        self.replies = {seat: list(v) for seat, v in replies.items()}
        self.calls: list[str] = []
        self.prompts: list[list[dict[str, str]]] = []

    def __call__(self, seat: str, messages: list[dict[str, str]]) -> str:
        self.calls.append(seat)
        self.prompts.append(messages)
        return self.replies[seat].pop(0)


OPPOSED = {PO: [proposal(), proposal()], DA: [challenge("oppose"), challenge("oppose")]}


class Workspace:
    def __init__(
        self, q: QuestionRecord, seats: Seats, corrections: list[str] | None = None
    ) -> None:
        self.q = q
        self.saved: list[QuestionRecord] = []
        self.emails: list[tuple[str, str]] = []
        self.turns: list[list[Turn]] = []
        self.deps = JudgmentDeps(
            get=lambda _id: self.q.model_copy(deep=True),
            save=lambda r: self.saved.append(r.model_copy(deep=True)),
            state_for=lambda _q: "Project goal: a demo site",
            call=seats,
            worst_case_usd=lambda _s: 0.05,
            spent_today=lambda _now: (0, 0.0),
            send=lambda s, b: self.emails.append((s, b)),
            record_turns=lambda _run, _q, turns: self.turns.append(turns),
            corrections_for=lambda _q: corrections or [],
        )

    def run(self) -> str:
        return run_judgment(str(self.q.id), deps=self.deps, now=NOW)

    @property
    def result(self) -> QuestionRecord:
        return self.saved[-1]


# ---- the CTO step (D5) -----------------------------------------------------------


def test_cto_finds_a_lower_risk_step_and_the_judge_accepts_it() -> None:
    seats = Seats(**OPPOSED, **{CTO: [cto("Ship text-only behind a flag")],
                                JUDGE: [ruling("medium")]})  # fmt: skip
    w = Workspace(_q(), seats)
    out = w.run()
    assert seats.calls == [PO, DA, PO, DA, CTO, JUDGE]
    q = w.result
    assert out.startswith("decided (medium risk")
    assert q.status is QuestionStatus.DECIDED and q.decided_by == CTO == q.answered_by
    assert q.decision == "Ship text-only behind a flag" and q.follow_ups == ["Flag it"]
    assert "The CTO decided" in w.emails[0][0]  # medium: told at once
    assert [t.seat for t in w.turns[0]][-2:] == [CTO, JUDGE]  # the meeting record shows it


def test_no_lower_risk_step_sends_the_owner_a_recommendation() -> None:
    seats = Seats(**OPPOSED, **{CTO: [cto("")]})
    w = Workspace(_q(), seats)
    w.run()
    q = w.result
    assert JUDGE not in seats.calls
    assert q.status is QuestionStatus.ASKED and q.authority == "owner"
    assert q.decide_at == NOW + 96 * H and q.nudges_sent == 0
    assert q.recommendation and "The crew's pick: Email only" in q.recommendation
    subject, body = w.emails[0]
    assert (
        "Needs you" in subject and "The CTO's recommendation" in body and "1 day vs 1 week" in body
    )


def test_cto_step_judged_high_goes_to_the_owner() -> None:
    seats = Seats(**OPPOSED, **{CTO: [cto("Change the pricing page")], JUDGE: [ruling("high")]})
    w = Workspace(_q(), seats)
    w.run()
    assert w.result.authority == "owner" and w.result.risk == "high"


def test_cto_step_that_would_merge_is_not_judged() -> None:
    seats = Seats(**OPPOSED, **{CTO: [cto("Merge the PR behind a flag")]})
    w = Workspace(_q(), seats)
    w.run()
    assert JUDGE not in seats.calls and w.result.authority == "owner"


def test_unreadable_cto_reply_goes_to_the_owner() -> None:
    # Two unreadable replies: the first earns one retry with the schema
    # error fed back (#424); only the second failure ends the CTO step.
    seats = Seats(**OPPOSED, **{CTO: ["no json here", "still no json"]})
    w = Workspace(_q(), seats)
    w.run()
    assert seats.calls.count(CTO) == 2
    assert w.result.authority == "owner" and "CTO step failed" in (w.result.escalation_reason or "")
    # The parse failure is recorded as machinery detail on the question,
    # not blended into the crew's reasoning.
    assert w.result.meeting_failure is not None and "still no json" in w.result.meeting_failure


def test_owner_only_question_skips_both_po_and_cto() -> None:
    seats = Seats()
    w = Workspace(_q("Should we change the price of the paid plan?"), seats)
    w.run()
    assert seats.calls == [] and w.result.authority == "owner" and w.result.risk == "high"


# ---- telling the owner (D5b) -----------------------------------------------------


def test_low_risk_decision_waits_for_the_digest_medium_is_emailed() -> None:
    low = Workspace(_q(), Seats(**{PO: [proposal()], DA: [challenge()], JUDGE: [ruling()]}))
    low.run()
    assert low.result.status is QuestionStatus.DECIDED and low.emails == []

    medium = Workspace(
        _q(), Seats(**{PO: [proposal(risk="medium")], DA: [challenge()], JUDGE: [ruling()]})
    )
    medium.run()
    assert medium.result.risk == "medium" and "The PO decided" in medium.emails[0][0]


def _decided(text: str, at: datetime, **kw: Any) -> QuestionRecord:
    return _q(text, status=QuestionStatus.DECIDED, decision=f"do {text}", risk="low",
              decided_by="product_owner", meeting_at=at, **kw)  # fmt: skip


def _sweep(rows: dict[Any, QuestionRecord], at: datetime, **kw: Any) -> tuple[Any, list[Any]]:
    emails: list[tuple[str, str, str]] = []
    report = run_question_sweep(
        [LiveQuestion("t", q) for q in rows.values()], now=at,
        save=lambda r: rows.__setitem__(r.id, r.model_copy(deep=True)),
        pr_state=lambda _u: None, decision_state=lambda _d: None,
        send=lambda t, s, b: emails.append((t, s, b)), **kw,
    )  # fmt: skip
    return report, emails


def test_daily_digest_batches_low_risk_decisions_once_a_day() -> None:
    a, b = _decided("A", NOW - 2 * H), _decided("B", NOW - H)
    rows = {a.id: a, b.id: b}
    _, emails = _sweep(rows, NOW)
    assert len(emails) == 1 and "decided 2 low-risk questions" in emails[0][1]
    assert "do A" in emails[0][2] and "do B" in emails[0][2]
    assert all(r.digested_at == NOW for r in rows.values())

    c = _decided("C", NOW + H)
    rows[c.id] = c
    _, emails = _sweep(rows, NOW + 2 * H)
    assert emails == []  # one digest a day
    _, emails = _sweep(rows, NOW + 24 * H)
    assert len(emails) == 1 and "do C" in emails[0][2] and "do A" not in emails[0][2]


def test_medium_decisions_are_not_in_the_digest() -> None:
    m = _decided("M", NOW - H)
    m.risk = "medium"
    _, emails = _sweep({m.id: m}, NOW)
    assert emails == []


# ---- override, reopen, learning ---------------------------------------------------


def test_answering_a_decision_overrides_it_and_a_drop_reopens(tmp_path: Any) -> None:
    store = QuestionStore(tmp_path / "q.json")
    decided = _decided("A", NOW - H)
    dropped = _q("B", status=QuestionStatus.DROPPED)
    store.save(decided)
    store.save(dropped)
    o = answer_question(decided.id, store=store, answer="SSO first", answered_by="operator")
    assert o.status is QuestionStatus.ANSWERED and o.overridden_decision == "do A"
    assert o.overridden_at is not None and o.answer == "SSO first"
    r = answer_question(dropped.id, store=store, answer="Go ahead", answered_by="operator")
    assert r.reopened_at is not None and r.overridden_decision is None


def test_override_becomes_a_correction_and_a_standing_decision_a_pattern() -> None:
    overridden = _decided("A", NOW - 2 * H, overridden_decision="do A", answer="SSO first",
                          answered_by="operator")  # fmt: skip
    overridden.status = QuestionStatus.ANSWERED
    stood = _decided("B", NOW - 8 * 24 * H, digested_at=NOW - 8 * 24 * H)
    young = _decided("C", NOW - 2 * 24 * H, digested_at=NOW - 2 * 24 * H)
    plain = _q("D", status=QuestionStatus.ANSWERED, answer="x")  # no meeting: no note
    rows = {q.id: q for q in (overridden, stood, young, plain)}
    learned: list[tuple[str, str]] = []

    def learn(_t: str, q: QuestionRecord, kind: str) -> None:
        learned.append((q.question, kind))

    _sweep(rows, NOW, learn=learn)
    assert sorted(learned) == [("A", "correction"), ("B", "pattern")]
    assert rows[overridden.id].learning_recorded_at == NOW
    _sweep(rows, NOW + 24 * H, learn=learn)
    assert len(learned) == 2  # once each


def test_corrections_reach_the_prompts_and_twice_raises_the_floor() -> None:
    corrections = ["the owner overrode X", "the owner overrode Y"]
    seats = Seats(**{PO: [proposal()], DA: [challenge()], JUDGE: [ruling()]})
    w = Workspace(_q(), seats, corrections=corrections)
    w.run()
    po_prompt, judge_prompt = seats.prompts[0][1]["content"], seats.prompts[2][1]["content"]
    assert "the owner overrode X" in po_prompt and "the owner overrode Y" in judge_prompt
    assert w.result.risk == "medium"  # PO and judge said low; overridden twice here
    assert w.emails  # medium: emailed, not digested


# ---- planning input (D5b) ---------------------------------------------------------


def test_planning_notes_carry_answers_decisions_and_drops() -> None:
    qs = [
        _q("Who is the user?", status=QuestionStatus.ANSWERED, answer="Indie devs",
           answered_at=NOW - H, overridden_decision="Enterprises"),
        _decided("Which flow?", NOW - 2 * H),
        _q("Raise the budget?", status=QuestionStatus.DROPPED, decide_at=NOW - 3 * H),
        _q("Other project?", project="other", status=QuestionStatus.ANSWERED, answer="x",
           answered_at=NOW - H),
        _q("Ancient?", status=QuestionStatus.ANSWERED, answer="old",
           answered_at=NOW - 60 * 24 * H),
        _q("Still open?"),
    ]  # fmt: skip
    text = planning_notes(qs, "demo-site", NOW)
    assert (
        'The owner answered (overrides the crew\'s decision): "Who is the user?" -> Indie devs'
        in text
    )
    assert 'Decided by the PO (owner silent): "Which flow?" -> do Which flow?' in text
    assert "Follow-ups to plan" not in text  # none recorded on that decision
    assert 'DROPPED, unanswered: "Raise the budget?"' in text
    assert "Other project?" not in text and "Ancient?" not in text and "Still open?" not in text
    assert text.index("Who is the user?") < text.index("Which flow?")  # newest first


def test_planning_notes_list_follow_ups_and_are_empty_without_outcomes() -> None:
    d = _decided("Which flow?", NOW - H, follow_ups=["Plan SSO later"])
    assert "Follow-ups to plan: Plan SSO later" in planning_notes([d], "demo-site", NOW)
    assert planning_notes([_q()], "demo-site", NOW) == ""


@pytest.mark.parametrize("n", [0, 1])
def test_one_correction_does_not_raise_the_floor(n: int) -> None:
    seats = Seats(**{PO: [proposal()], DA: [challenge()], JUDGE: [ruling()]})
    w = Workspace(_q(), seats, corrections=["c"] * n)
    w.run()
    assert w.result.risk == "low"
