"""The PO's judged meeting (openspec question-deadlines D3, D4)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from minions.jobs.models import Job, JobKind, po_judgment_key
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions import judgment as jm
from minions.questions.judgment import (
    CTO,
    DA,
    JUDGE,
    PO,
    JudgmentDeps,
    WaitForBudgetError,
    acts_around_gates,
    free_tier_allowed,
    hold_meeting,
    max_risk,
    run_judgment,
)
from minions.questions.sweep import LiveQuestion, run_question_sweep
from minions.scheduled.worker import JobDeferredError, JobFailedError, make_po_judgment_handler

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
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
        "nudges_sent": 2,
        "decide_at": NOW,
        "judgment_queued_at": NOW,
        "created_at": NOW - 100 * H,
    }
    fields.update(kw)
    return QuestionRecord.model_validate(fields)


def proposal(decision: str = "Ship the email flow first; defer SSO.", **kw: Any) -> str:
    body = {
        "decision": decision,
        "rationale": "Smallest step; email covers the first users.",
        "alternatives": ["SSO first"],
        "reversible": True,
        "follow_ups": ["Open an issue for SSO next sprint"],
        "risk": "low",
        "risk_reason": "reversible within a sprint",
    }
    body.update(kw)
    return "```json\n" + json.dumps(body) + "\n```"


def challenge(verdict: str = "support", strongest: str = "SSO users exist") -> str:
    return json.dumps(
        {"objections": [strongest], "verdict": verdict, "strongest_objection": strongest}
    )


def ruling(risk: str = "low", answered: bool = True, verdict: str = "decide") -> str:
    return json.dumps(
        {
            "risk": risk,
            "risk_reason": "rubric",
            "objections_answered": answered,
            "verdict": verdict,
            "reason": "fits the charter",
        }
    )


class Seats:
    """Scripted replies per seat, and a log of who was called."""

    def __init__(self, **replies: list[str]) -> None:
        self.replies = {seat: list(v) for seat, v in replies.items()}
        self.calls: list[str] = []
        self.prompts: list[list[dict[str, str]]] = []

    def __call__(self, seat: str, messages: list[dict[str, str]]) -> str:
        self.calls.append(seat)
        self.prompts.append(messages)
        return self.replies[seat].pop(0)


def meet(seats: Seats, q: QuestionRecord | None = None, **kw: Any) -> jm.MeetingResult:
    return hold_meeting(
        q or _q(), state="Project goal: a demo site", call=seats,
        worst_case_usd=lambda _s: 0.05, **kw,
    )  # fmt: skip


def test_low_risk_supported_proposal_is_decided() -> None:
    seats = Seats(**{PO: [proposal()], DA: [challenge()], JUDGE: [ruling()]})
    r = meet(seats)
    assert r.outcome == "decided" and r.risk == "low"
    assert seats.calls == [PO, DA, JUDGE]
    assert [t.seat for t in r.turns] == [PO, DA, JUDGE]
    assert r.cost_usd == pytest.approx(0.15)


def test_devils_advocate_gets_the_project_state() -> None:
    seats = Seats(**{PO: [proposal()], DA: [challenge()], JUDGE: [ruling()]})
    meet(seats)
    da_prompt = seats.prompts[1]
    assert "CURRENT state" in da_prompt[0]["content"]
    assert "Project goal: a demo site" in da_prompt[1]["content"]
    assert "Ship the email flow first" in da_prompt[1]["content"]


def test_revise_gives_the_po_one_round_then_the_da_looks_again() -> None:
    seats = Seats(**{
        PO: [proposal(), proposal(answers_to_objections="SSO users get a waitlist")],
        DA: [challenge("revise"), challenge("support")],
        JUDGE: [ruling()],
    })  # fmt: skip
    r = meet(seats)
    assert seats.calls == [PO, DA, PO, DA, JUDGE] and r.outcome == "decided"
    assert "SSO users get a waitlist" in r.turns[2].content


def test_still_opposed_after_revision_is_escalated_without_a_judge() -> None:
    seats = Seats(**{
        PO: [proposal(), proposal()], DA: [challenge("oppose"), challenge("oppose")],
    })  # fmt: skip
    r = meet(seats)
    assert r.outcome == "escalated" and "still opposes" in r.reason
    assert JUDGE not in seats.calls


@pytest.mark.parametrize(
    ("floor", "po", "judge", "final"),
    [
        (None, "medium", "low", "medium"),  # the judge can't lower the PO's call
        (None, "low", "medium", "medium"),  # but can raise it
        ("medium", "low", "low", "medium"),  # nor lower a floor set before
    ],
)
def test_risk_only_goes_up(floor: Any, po: str, judge: str, final: str) -> None:
    seats = Seats(**{PO: [proposal(risk=po)], DA: [challenge()], JUDGE: [ruling(judge)]})
    r = meet(seats, floor=floor)
    assert r.risk == final and r.outcome == "decided"


def test_high_risk_from_the_judge_is_escalated() -> None:
    seats = Seats(**{PO: [proposal()], DA: [challenge()], JUDGE: [ruling("high")]})
    r = meet(seats)
    assert r.outcome == "escalated" and r.risk == "high"


def test_unanswered_objections_are_escalated() -> None:
    seats = Seats(**{PO: [proposal()], DA: [challenge()], JUDGE: [ruling(answered=False)]})
    r = meet(seats)
    assert r.outcome == "escalated" and "objections not answered" in r.reason


@pytest.mark.parametrize(
    ("decision", "acts"),
    [
        ("Merge the PR as it is.", True),
        ("Approve the sprint proposal so work can start.", True),
        ("Turn on auto-merge for this repo.", True),
        ("Close the PR without merging it; reopen as two smaller PRs.", False),
        ("Ask for one more review round on the tests.", False),
        ("Do not approve the proposal yet; narrow it to the login page.", False),
    ],
)
def test_a_meeting_never_merges_or_approves(decision: str, acts: bool) -> None:
    assert acts_around_gates(decision) is acts
    seats = Seats(**{PO: [proposal(decision)], DA: [challenge()], JUDGE: [ruling()]})
    r = meet(seats)
    assert (r.outcome == "escalated") is acts


def test_meeting_stops_at_its_cap() -> None:
    seats = Seats(**{PO: [proposal(), proposal()], DA: [challenge("revise")]})
    r = hold_meeting(_q(), state="", call=seats, worst_case_usd=lambda _s: 0.3, cap_usd=0.75)
    assert r.outcome == "escalated" and "$0.75 cap" in r.reason
    assert seats.calls == [PO, DA]  # the third call would pass the cap
    assert r.cost_usd == pytest.approx(0.6)


def test_reply_schemas_accept_the_shapes_models_actually_send() -> None:
    # The exact payloads from the field (#424): DA objections as
    # {"id", "text"} objects, CTO costs keyed by option letter.
    c = jm.Challenge.model_validate(
        {
            "objections": [{"id": 1, "text": "one"}, {"id": 2, "text": "two"}],
            "verdict": "revise",
        }
    )
    assert c.objections == ["one", "two"]
    reply = jm.CtoReply.model_validate({"costs": {"A": "cheap", "B": "dear"}})
    assert reply.costs == "A: cheap; B: dear"


def test_da_objections_as_id_text_objects_are_coerced() -> None:
    raw = json.dumps(
        {
            "objections": [
                {"id": 1, "text": "The typecheck step verifies nothing."},
                {"id": 2, "text": "Costs are understated."},
            ],
            "verdict": "support",
            "strongest_objection": "The typecheck step verifies nothing.",
        }
    )
    seats = Seats(**{PO: [proposal()], DA: [raw], JUDGE: [ruling()]})
    r = meet(seats)
    assert r.outcome == "decided" and r.challenge is not None
    assert r.challenge.objections == [
        "The typecheck step verifies nothing.",
        "Costs are understated.",
    ]
    assert seats.calls == [PO, DA, JUDGE]  # coercion needed no retry


def test_unreadable_reply_is_retried_once_with_the_error_fed_back() -> None:
    seats = Seats(**{
        PO: ["I think we should ship it.", proposal()],
        DA: [challenge()],
        JUDGE: [ruling()],
    })  # fmt: skip
    r = meet(seats)
    assert r.outcome == "decided"
    assert seats.calls == [PO, PO, DA, JUDGE]  # exactly one retry
    retry_prompt = seats.prompts[1]
    assert retry_prompt[-2]["content"] == "I think we should ship it."
    assert "could not be read" in retry_prompt[-1]["content"]


def test_still_unreadable_after_the_retry_is_a_machinery_failure() -> None:
    seats = Seats(**{PO: ["ship it, trust me", "still not json"]})
    r = meet(seats)
    assert seats.calls == [PO, PO]  # one retry, then it stops
    assert r.failure_kind == "machinery"
    assert r.machinery_error is not None and "still not json" in r.machinery_error


PR_URL = "https://github.com/acme-labs/demo-site/pull/4"
GATE_REASON = "the decision would merge or approve something; only the owner may"


def _consent_settings(merge: str = "crew_low_medium", consent: bool = True) -> Any:
    from minions.settings.model import Consent, Permissions, ProjectSettings

    return ProjectSettings(
        permissions=Permissions(
            merge=merge,  # type: ignore[arg-type]
            consent=Consent.granted(NOW) if consent else None,
        )
    )


def _pr_q(**kw: Any) -> QuestionRecord:
    return _q(related_pr_url=PR_URL, blocks=f"pr:{PR_URL}", **kw)


def test_gate_released_by_crew_merge_permit_for_a_pr_bound_question() -> None:
    # (i) consent-on settings + PR-bound + low risk: the PO may decide.
    seats = Seats(**{
        PO: [proposal("Merge the PR as it is.", risk="low", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling("low")],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: _consent_settings())
    assert r.outcome == "decided" and r.risk == "low"


def test_gate_released_at_medium_risk_with_crew_low_medium() -> None:
    seats = Seats(**{
        PO: [proposal("Merge the PR as it is.", risk="medium", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling("medium")],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: _consent_settings())
    assert r.outcome == "decided" and r.risk == "medium"


@pytest.mark.parametrize(
    "settings",
    [
        _consent_settings(merge="owner_only"),  # owner merges everything
        _consent_settings(consent=False),  # crew option but no consent
        _consent_settings(merge="crew_low"),  # crew_low does not cover medium
    ],
)
def test_gate_stands_when_the_permit_denies(settings: Any) -> None:
    # (ii) owner_only / no-consent / risk above the crew cap: exact old stop.
    risk = "medium" if settings.permissions.merge == "crew_low" else "low"
    seats = Seats(**{
        PO: [proposal("Merge the PR as it is.", risk=risk, pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling(risk)],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: settings)
    assert r.outcome == "escalated" and r.reason == GATE_REASON and r.risk == "high"


def test_gate_stands_without_settings() -> None:
    # (iii) settings_for returns None (and when it is not wired at all).
    seats = Seats(**{
        PO: [proposal("Merge the PR as it is.", pr_action="merge")], DA: [challenge()], JUDGE: [ruling()],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: None)
    assert r.outcome == "escalated" and r.reason == GATE_REASON
    seats2 = Seats(**{
        PO: [proposal("Merge the PR as it is.", pr_action="merge")], DA: [challenge()], JUDGE: [ruling()],
    })  # fmt: skip
    r2 = meet(seats2, _pr_q())
    assert r2.outcome == "escalated" and r2.reason == GATE_REASON


def test_gate_stands_at_high_risk_even_with_consent() -> None:
    # (iv) may() never allows high risk, consent or not.
    seats = Seats(**{
        PO: [proposal("Merge the PR as it is.", risk="high", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling("high")],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: _consent_settings())
    assert r.outcome == "escalated" and r.reason == GATE_REASON and r.risk == "high"


def test_gate_stands_for_a_question_not_bound_to_a_pr() -> None:
    # Consent alone does not release a direction/sprint approval.
    seats = Seats(**{
        PO: [proposal("Approve the sprint proposal so work can start.")],
        DA: [challenge()], JUDGE: [ruling()],
    })  # fmt: skip
    r = meet(seats, _q(), settings_for=lambda _q: _consent_settings())
    # D-A4 narrowed the reason: an approval stop names the approval.
    assert r.outcome == "escalated"
    assert r.reason == "the decision would approve something; only the owner may"


def test_approve_a_sprint_proposal_on_a_pr_question_is_owner_only() -> None:
    # Dot's probe 2 (clean-sprint-unblock D-A4): a PR reference on the
    # question plus saved crew-merge consent must not let an approval
    # through — approving a sprint proposal is the owner's alone, even
    # when the proposal carries a typed merge action for another purpose.
    seats = Seats(**{
        PO: [proposal("Approve the entire next sprint proposal", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling()],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: _consent_settings())
    assert r.outcome == "escalated"
    assert r.reason == "the decision would approve something; only the owner may"


def test_gate_stands_for_a_prose_merge_without_a_typed_action() -> None:
    # D-A4: the permit clears only a typed pr_action="merge" on the bound
    # PR. Merge wording in the decision prose, with live consent, is not
    # enough — that is the prose/typed asymmetry of D-A1 at the stop.
    seats = Seats(**{
        PO: [proposal("Merge the PR as it is.", risk="low")],
        DA: [challenge()], JUDGE: [ruling("low")],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: _consent_settings())
    assert r.outcome == "escalated" and r.reason == GATE_REASON


def test_unbound_question_typed_merge_proposal_escalates_despite_live_consent() -> None:
    # D-A5 (Amendment 1 / A1): a question with NO PR facts (no
    # related_pr_*, no pr: blocks, kind not merge_pr) cannot be bound
    # by the proposal itself — a typed pr_action="merge" plus live
    # saved consent still escalates with the owner-action stop, is
    # never DECIDED, and _permit_allows_merge is False. The legacy
    # proposal-fallback helper is gone, so no caller can reintroduce
    # model self-binding.
    assert not hasattr(jm, "is_pr_bound")
    q = _q()
    assert q.related_pr_url is None and q.related_pr_repo is None
    assert q.related_pr_number is None and not (q.blocks or "").startswith("pr:")
    assert q.kind != "merge_pr"
    assert jm.is_pr_bound_facts(q) is False
    prop = jm.Proposal(decision="Merge the PR as it is.", pr_action="merge")
    assert prop.pr_action == "merge"
    assert jm._permit_allows_merge(lambda _q: _consent_settings(), q, prop, "low") is False
    seats = Seats(**{
        PO: [proposal("Merge the PR as it is.", risk="low", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling("low")],
    })  # fmt: skip
    r = meet(seats, q, settings_for=lambda _q: _consent_settings())
    assert r.outcome == "escalated" and r.reason == GATE_REASON


def test_typed_merge_with_neutral_prose_needs_the_permit_on_an_unbound_question() -> None:
    # PR-A3 (Dot's re-probe): the typed action is the authority surface.
    # Neutral prose ("send this back through the review path") + typed
    # merge on an UNBOUND question with no settings at all escalates at
    # decision — the prose regex is not the boundary.
    seats = Seats(**{
        PO: [proposal("Send this back through the review path.", risk="low", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling("low")],
    })  # fmt: skip
    r = meet(seats, _q())
    assert r.outcome == "escalated" and r.reason == GATE_REASON


def test_typed_merge_with_neutral_prose_needs_live_consent_on_a_bound_question() -> None:
    # PR-A3: bound question, consent revoked — neutral prose does not
    # carry the typed merge past the permit at decision time.
    seats = Seats(**{
        PO: [proposal("Send this back through the review path.", risk="low", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling("low")],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: _consent_settings(consent=False))
    assert r.outcome == "escalated" and r.reason == GATE_REASON


def test_typed_merge_with_neutral_prose_decides_under_the_permit() -> None:
    # PR-A3 happy path: bound + covering consent, typed merge only —
    # decides exactly as the prose-merge path did, no extra calls.
    seats = Seats(**{
        PO: [proposal("Send this back through the review path.", risk="low", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling("low")],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: _consent_settings())
    assert r.outcome == "decided" and seats.calls == [PO, DA, JUDGE]


def test_authorize_a_sprint_proposal_with_typed_merge_is_owner_only() -> None:
    # PR-A3: "Authorize the next sprint proposal so work can start" is
    # approval-kind intent — owner-only always, even with a typed merge
    # action and live consent on a bound question.
    seats = Seats(**{
        PO: [proposal(
            "Authorize the next sprint proposal so work can start.",
            risk="low", pr_action="merge",
        )],
        DA: [challenge()], JUDGE: [ruling("low")],
    })  # fmt: skip
    r = meet(seats, _pr_q(), settings_for=lambda _q: _consent_settings())
    assert r.outcome == "escalated"
    assert r.reason == "the decision would approve something; only the owner may"


def test_cto_typed_merge_consults_the_permit_at_the_meetings_final_judged_risk() -> None:
    # PR-A3: the CTO consult uses the meeting's final judged risk, not
    # merely the floor (q.risk). The meeting was judged high; the floor
    # is low and crew_low_medium would pass at low — the typed merge
    # still escalates, and the step is never re-judged.
    from minions.questions.judgment import hold_cto

    meeting = jm.MeetingResult("escalated", "judged high", "high", "rubric")
    cto = json.dumps(
        {
            "step": "Send this back through the review path.",
            "rationale": "it is green",
            "pr_action": "merge",
        }
    )
    seats = Seats(**{CTO: [cto]})
    r = hold_cto(
        _pr_q(), meeting, state="", call=seats, worst_case_usd=lambda _s: 0.05,
        floor="low", settings_for=lambda _q: _consent_settings(),
    )  # fmt: skip
    assert r.outcome == "escalated" and JUDGE not in seats.calls


def test_cto_step_approving_a_sprint_is_owner_only() -> None:
    from minions.questions.judgment import hold_cto

    meeting = jm.MeetingResult("escalated", "judge escalated", "medium", "rubric")
    cto = json.dumps(
        {"step": "Approve the sprint proposal so work can start.", "rationale": "unblocks"}
    )
    seats = Seats(**{CTO: [cto]})
    r = hold_cto(
        _pr_q(), meeting, state="", call=seats, worst_case_usd=lambda _s: 0.05,
        settings_for=lambda _q: _consent_settings(),
    )  # fmt: skip
    assert r.outcome == "escalated" and JUDGE not in seats.calls


def test_cto_step_gate_consults_the_permit_too() -> None:
    from minions.questions.judgment import hold_cto

    meeting = jm.MeetingResult("escalated", "judge escalated", "medium", "rubric")
    cto = json.dumps(
        {"step": "Merge the PR as it is.", "rationale": "it is green", "pr_action": "merge"}
    )
    seats = Seats(**{CTO: [cto], JUDGE: [ruling("low")]})
    r = hold_cto(
        _pr_q(), meeting, state="", call=seats, worst_case_usd=lambda _s: 0.05,
        settings_for=lambda _q: _consent_settings(),
    )  # fmt: skip
    assert r.outcome == "decided" and r.decided_by == CTO
    seats2 = Seats(**{CTO: [cto]})
    r2 = hold_cto(
        _pr_q(), meeting, state="", call=seats2, worst_case_usd=lambda _s: 0.05,
        settings_for=lambda _q: None,
    )  # fmt: skip
    assert r2.outcome == "escalated" and JUDGE not in seats2.calls


@pytest.mark.parametrize(
    ("cadence", "expected"),
    [
        (timedelta(hours=168), timedelta(hours=84)),
        (timedelta(hours=1), timedelta(hours=4)),  # floor
        (timedelta(hours=720), timedelta(hours=96)),  # cap
        (None, timedelta(hours=96)),
        (timedelta(hours=8), timedelta(hours=4)),
        (timedelta(hours=192), timedelta(hours=96)),
    ],
)
def test_escalation_deadline_scales_with_cadence(cadence: Any, expected: Any) -> None:
    assert jm.escalation_deadline(cadence) == expected


def test_apply_result_uses_the_scaled_owner_deadline() -> None:
    q = _q()
    result = jm.MeetingResult("escalated", "some reason", "medium", "rubric")
    jm.apply_result(q, result, now=NOW, run_id="r1", owner_deadline=timedelta(hours=4))
    assert q.status is QuestionStatus.ASKED and q.decide_at == NOW + 4 * H


def test_max_risk() -> None:
    assert max_risk(None, "low") == "low"
    assert max_risk("medium", "low", "high") == "high"
    assert max_risk(None, None) == "medium"  # nothing known: not low


# ---- the job --------------------------------------------------------------------


class Workspace:
    def __init__(
        self,
        q: QuestionRecord,
        seats: Seats,
        spent: tuple[int, float] = (0, 0.0),
        owner_deadline: timedelta | None = None,
        settings_for: Any = None,
    ):
        self.q = q
        self.saved: list[QuestionRecord] = []
        self.emails: list[tuple[str, str]] = []
        self.turns: list[tuple[str, list[jm.Turn]]] = []
        extra: dict[str, Any] = {}
        if owner_deadline is not None:
            extra["owner_deadline"] = owner_deadline
        if settings_for is not None:
            extra["settings_for"] = settings_for
        self.deps = JudgmentDeps(
            get=lambda _id: self.q.model_copy(deep=True),
            save=lambda q: self.saved.append(q.model_copy(deep=True)),
            state_for=lambda _q: "Project goal: a demo site",
            call=seats,
            worst_case_usd=lambda _s: 0.05,
            spent_today=lambda _now: spent,
            send=lambda s, b: self.emails.append((s, b)),
            record_turns=lambda run, _q, turns: self.turns.append((run, turns)),
            **extra,
        )

    def run(self) -> str:
        return run_judgment(str(self.q.id), deps=self.deps, now=NOW)


def test_decided_question_records_the_meeting_and_tells_the_owner() -> None:
    # Medium risk: emailed at once (low risk waits for the daily digest, chunk 3).
    seats = Seats(**{PO: [proposal(risk="medium")], DA: [challenge()], JUDGE: [ruling()]})
    w = Workspace(_q(), seats)
    out = w.run()
    q = w.saved[-1]
    assert out.startswith("decided (medium risk")
    assert q.status is QuestionStatus.DECIDED and q.answered_by == "product_owner"
    assert q.decision == q.answer == "Ship the email flow first; defer SSO."
    assert q.devils_advocate == "SSO users exist" and q.judge_verdict
    assert q.follow_ups == ["Open an issue for SSO next sprint"]
    assert q.meeting_run_id and q.meeting_at == NOW and q.meeting_cost_usd == pytest.approx(0.15)
    assert len(w.turns) == 1 and len(w.turns[0][1]) == 3
    subject, body = w.emails[0]
    assert "The PO decided" in subject and "override" in body and "SSO users exist" in body


def test_escalated_question_goes_back_to_the_owner_with_a_fresh_clock() -> None:
    # The CTO finds no lower-risk step (chunk 3), so the owner decides.
    no_step = json.dumps({"step": "", "options": ["A", "B"], "pick": "A"})
    seats = Seats(**{
        PO: [proposal(), proposal()], DA: [challenge("oppose"), challenge("oppose")],
        CTO: [no_step],
    })  # fmt: skip
    w = Workspace(_q(), seats)
    w.run()
    q = w.saved[-1]
    assert q.status is QuestionStatus.ASKED and q.authority == "owner"
    assert q.asked_at == NOW and q.nudges_sent == 0 and q.decide_at == NOW + 96 * H
    assert "Needs you" in w.emails[0][0] and "dropped" in w.emails[0][1]

    # The sweep now treats it as the owner's: reminders, then dropped. No meeting.
    queued: list[str] = []
    rows = {q.id: q}
    for hours in (24, 72, 96):
        run_question_sweep(
            [LiveQuestion("t", r) for r in rows.values()], now=NOW + hours * H,
            save=lambda r: rows.__setitem__(r.id, r), pr_state=lambda _u: None,
            decision_state=lambda _d: None, send=lambda *_a: None,
            queue_judgment=lambda _t, r: queued.append(str(r.id)),
        )  # fmt: skip
    assert rows[q.id].status is QuestionStatus.DROPPED and queued == []


def test_escalated_question_uses_a_scaled_deps_deadline() -> None:
    no_step = json.dumps({"step": "", "options": ["A"], "pick": "A"})
    seats = Seats(**{
        PO: [proposal(), proposal()], DA: [challenge("oppose"), challenge("oppose")],
        CTO: [no_step],
    })  # fmt: skip
    w = Workspace(_q(), seats, owner_deadline=timedelta(hours=4))
    w.run()
    assert w.saved[-1].decide_at == NOW + 4 * H


def test_run_judgment_decides_a_pr_merge_under_the_permit() -> None:
    seats = Seats(**{
        PO: [proposal("Merge the PR as it is.", risk="low", pr_action="merge")],
        DA: [challenge()], JUDGE: [ruling("low")],
    })  # fmt: skip
    w = Workspace(_pr_q(), seats, settings_for=lambda _q: _consent_settings())
    out = w.run()
    assert out.startswith("decided") and w.saved[-1].status is QuestionStatus.DECIDED


def test_cto_costs_as_an_option_keyed_dict_are_coerced() -> None:
    # The exact shape from the field (#424): costs keyed by option letter.
    cto = json.dumps(
        {
            "step": "",
            "options": ["A", "B"],
            "pick": "A",
            "costs": {"A": "~15 minutes to add the helper", "B": "a day of rework"},
        }
    )
    seats = Seats(**{
        PO: [proposal(), proposal()], DA: [challenge("oppose"), challenge("oppose")],
        CTO: [cto],
    })  # fmt: skip
    w = Workspace(_q(), seats)
    w.run()
    q = w.saved[-1]
    assert q.authority == "owner"  # the meeting really escalated; the owner decides
    assert q.recommendation is not None
    assert "A: ~15 minutes to add the helper" in q.recommendation
    assert "B: a day of rework" in q.recommendation
    assert q.meeting_failure is None


def test_machinery_failure_never_reaches_the_owner() -> None:
    seats = Seats(**{PO: ["ship it, trust me", "still not json"]})
    w = Workspace(_q(), seats)
    out = w.run()
    q = w.saved[-1]
    assert out.startswith("machinery failure")
    assert CTO not in seats.calls  # no CTO step on a meeting that never happened
    assert w.emails == []  # no "the crew would not decide" email
    # The question stays with the PO for a later meeting; nothing about it
    # claims the crew considered the question and refused it.
    assert q.status is QuestionStatus.ASKED and q.authority == "po"
    assert q.escalation_reason is None and q.decide_at == NOW  # owner clock untouched
    assert q.meeting_failure is not None and "still not json" in q.meeting_failure
    assert q.meeting_run_id and q.meeting_at == NOW


def test_owner_only_question_is_escalated_before_any_model() -> None:
    seats = Seats()
    w = Workspace(_q("Should we raise the monthly budget?"), seats)
    out = w.run()
    assert seats.calls == [] and out.startswith("escalated (high risk")
    assert w.saved[-1].authority == "owner" and w.turns == []


@pytest.mark.parametrize(
    "change",
    [
        {"status": QuestionStatus.ANSWERED},
        {"authority": "owner"},
        {"status": QuestionStatus.WITHDRAWN},
    ],
)
def test_nothing_runs_once_the_question_moved_on(change: dict[str, Any]) -> None:
    seats = Seats()
    w = Workspace(_q(**change), seats)
    assert w.run().startswith("skipped") and seats.calls == [] and w.saved == []


@pytest.mark.parametrize("spent", [(5, 0.0), (1, 2.9)])
def test_daily_cap_waits(spent: tuple[int, float]) -> None:
    w = Workspace(_q(), Seats(), spent=spent)
    with pytest.raises(WaitForBudgetError):
        w.run()


def test_handler_defers_on_the_daily_cap_and_fails_without_a_question() -> None:
    def run(_t: Any, _q: str) -> str:
        raise WaitForBudgetError("cap")

    handle = make_po_judgment_handler(run=run)
    job = Job(tenant_id=uuid4(), project="demo-site", kind=JobKind.PO_JUDGMENT, run_at=NOW,
              payload={"question_id": str(uuid4())})  # fmt: skip
    with pytest.raises(JobDeferredError):
        handle(job)
    with pytest.raises(JobFailedError):
        handle(job.model_copy(update={"payload": {}}))


def test_sweep_requeues_a_meeting_whose_job_died() -> None:
    q = _q(judgment_queued_at=NOW)
    queued: list[str] = []

    def sweep(at: datetime) -> None:
        run_question_sweep(
            [LiveQuestion("t", q)], now=at, save=lambda _r: None,
            pr_state=lambda _u: None, decision_state=lambda _d: None,
            send=lambda *_a: None, queue_judgment=lambda _t, r: queued.append(str(r.id)),
        )  # fmt: skip

    sweep(NOW + 2 * H)
    assert queued == []
    sweep(NOW + 25 * H)
    assert queued == [str(q.id)]


def test_one_job_per_question_and_authority() -> None:
    t, qid = uuid4(), uuid4()
    assert po_judgment_key(t, qid, "po") != po_judgment_key(t, qid, "cto")


def test_free_tier_only_for_the_founder_unless_opted_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIONS_CHAT_FREE_FALLBACK", raising=False)
    assert free_tier_allowed(True) and not free_tier_allowed(False)
    monkeypatch.setenv("MINIONS_CHAT_FREE_FALLBACK", "all")
    assert free_tier_allowed(False)


def test_migration_allows_every_job_kind() -> None:
    # The newest migration that redefines jobs.kind's CHECK must allow every kind.
    migrations = sorted(
        (Path(__file__).resolve().parents[1] / "src/minions/db/migrations").glob("*.sql")
    )
    sql = [m for m in migrations if "jobs_kind_check" in m.read_text()][-1].read_text()
    for kind in JobKind:
        assert f"'{kind.value}'" in sql


def test_project_state_lists_what_the_devils_advocate_needs() -> None:
    q = _q()
    answered = _q("Who is the user?", status=QuestionStatus.ANSWERED, answer="Indie devs",
                  answered_by="operator", answered_at=NOW - H)  # fmt: skip
    other = _q("Which analytics?", status=QuestionStatus.ESCALATED)

    class Run:
        pr_url = "https://github.com/acme-labs/demo-site/pull/7"
        pr_state = "open"
        completed_at = NOW

    text = jm.project_state(
        q, tenant_id="t", questions=[q, answered, other], decisions=[], runs=[Run()]
    )
    assert "pull/7 (open)" in text
    assert "Which analytics?" in text
    assert "A: Indie devs" in text
