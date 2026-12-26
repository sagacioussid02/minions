"""Beta R6: rulings are actions.

wordtally #5 used its two repair attempts and was escalated. The escalation
asked the owner to "reset the review round / retry counters", but nothing in
the worker ever read an answer, so the PR could only wait. These tests pin
the executor: an answered or decided escalation is carried out once.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.judgment import Proposal
from minions.questions.rulings import (
    apply_pr_rulings,
    normalize_pr_action,
    parse_pr_action,
)
from minions.questions.store import QuestionStore

T0 = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
TENANT = "9d24dd7e-0000-4000-8000-000000000001"


class _GH:
    def __init__(self) -> None:
        self.comments: list[str] = []
        self.closed: list[int] = []

    def __enter__(self) -> _GH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)

    def close_pull_request(self, *, number: int) -> None:
        self.closed.append(number)


def _manifest() -> Any:
    return SimpleNamespace(name="wordtally", source=SimpleNamespace(repo="duetclaude/wordtally"))


def _setup(
    tmp_path: Path, question: QuestionRecord, **rec: Any
) -> tuple[EngineerRunStore, QuestionStore, EngineerRunRecord]:
    runs = EngineerRunStore(tmp_path / "runs.json")
    questions = QuestionStore(tmp_path / "q.json")
    questions.save(question)
    fields: dict[str, Any] = {
        "decision_id": str(uuid4()),
        "project": "wordtally",
        "tenant_id": TENANT,
        "completed_at": T0,
        "pr_url": "https://github.com/duetclaude/wordtally/pull/5",
        "pr_number": 5,
        "pr_state": "open",
        "followup_attempts": 2,
        "review_round": 3,
        "escalated_question_id": str(question.id),
    }
    fields.update(rec)
    record = EngineerRunRecord(**fields)
    runs.update(record)
    return runs, questions, record


def _question(status: QuestionStatus, **kw: Any) -> QuestionRecord:
    return QuestionRecord(
        project="wordtally",
        asker_role="fix_decision",
        asker_agent_id="fix_decision@wordtally",
        target_role="operator",
        question="PR #5 used its repair attempts.",
        status=status,
        **kw,
    )


def _apply(
    runs: EngineerRunStore, questions: QuestionStore, gh: _GH, *, dry_run: bool = False
) -> list[Any]:
    return apply_pr_rulings(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _manifest()},
        questions_store=questions,
        engineer_runs_store=runs,
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        now=T0,
        dry_run=dry_run,
    )


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("Reset the counters and try again", "another_round"),
        ("another round please", "another_round"),
        ("close it", "close"),
        ("Close this PR, the approach is wrong", "close"),
        ("Leave it, I'll merge it myself", "leave"),
        ("keep it open", "leave"),
        ("don't close it, give it another round", "another_round"),
        ("hmm, not sure", None),
        ("close it or retry, your call", None),
        ("", None),
    ],
)
def test_written_answers_map_to_one_action(text: str, action: str | None) -> None:
    assert parse_pr_action(text) == action


def test_model_values_are_normalized() -> None:
    assert normalize_pr_action("Another round") == "another_round"
    assert normalize_pr_action("CLOSE") == "close"
    assert normalize_pr_action("merge") is None
    assert Proposal(decision="x", pr_action="merge").pr_action is None
    assert Proposal(decision="x", pr_action="leave").pr_action == "leave"


def test_owner_another_round_resets_the_loop_once(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer="Reset it and try another round")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH()

    out = _apply(runs, questions, gh)

    assert [o.status for o in out] == ["applied"]
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id is None
    assert after.followup_attempts == 0
    assert after.review_round == 0
    assert after.rounds_granted_by_crew == 0  # the owner's grant isn't counted
    assert after.ruling_applied_action == "another_round"
    assert "Another repair round" in gh.comments[0]
    assert gh.closed == []
    # A second pass does nothing: the escalation is cleared.
    assert _apply(runs, questions, gh) == []


def test_crew_close_closes_the_pr(tmp_path: Path) -> None:
    q = _question(QuestionStatus.DECIDED, decision="Close the PR.", pr_action="close")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH()

    out = _apply(runs, questions, gh)

    assert out[0].status == "applied" and out[0].action == "close"
    assert gh.closed == [5]
    after = runs.get(rec.decision_id)
    assert after is not None and after.pr_state == "closed"
    assert _apply(runs, questions, gh) == []


def test_leave_is_stamped_and_not_repeated(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer="leave it, I'll fix it")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH()

    assert _apply(runs, questions, gh)[0].action == "leave"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id == str(q.id)  # the repair loop stays off
    assert after.ruling_applied_question_id == str(q.id)
    assert gh.comments == [] and gh.closed == []
    assert _apply(runs, questions, gh) == []


def test_unclear_owner_answer_is_put_back_to_the_owner(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer="what happened here?")
    runs, questions, _rec = _setup(tmp_path, q)

    out = _apply(runs, questions, _GH())

    assert out[0].status == "reasked"
    back = questions.get(q.id)
    assert back is not None
    assert back.status is QuestionStatus.ASKED
    assert back.authority == "owner"
    assert "another round" in (back.recommendation or "")


def test_crew_grants_one_extra_round_then_asks_the_owner(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.DECIDED, decision="Give it one more round.", pr_action="another_round"
    )
    runs, questions, rec = _setup(tmp_path, q, rounds_granted_by_crew=1)

    out = _apply(runs, questions, _GH())

    assert out[0].status == "reasked"
    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id == str(q.id)
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ASKED


def test_old_prose_decision_is_read_or_reasked(tmp_path: Path) -> None:
    prose = _question(QuestionStatus.DECIDED, decision="Close it; replan next sprint.")
    runs, questions, _rec = _setup(tmp_path, prose)
    assert _apply(runs, questions, _GH())[0].action == "close"

    vague = _question(QuestionStatus.DECIDED, decision="Narrow the scope.")
    runs2, questions2, _ = _setup(tmp_path / "b", vague)
    assert _apply(runs2, questions2, _GH())[0].status == "reasked"


def test_waiting_questions_and_dry_runs_change_nothing(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ASKED)
    runs, questions, rec = _setup(tmp_path, q)
    assert _apply(runs, questions, _GH())[0].status == "waiting"

    q2 = _question(QuestionStatus.ANSWERED, answer="close it")
    runs2, questions2, rec2 = _setup(tmp_path / "b", q2)
    gh = _GH()
    assert _apply(runs2, questions2, gh, dry_run=True)[0].status == "applied"
    after = runs2.get(rec2.decision_id)
    assert after is not None and after.pr_state == "open" and gh.closed == []


def test_a_decided_meeting_carries_its_pr_action_onto_the_question() -> None:
    from datetime import timedelta

    from minions.questions.judgment import MeetingResult, apply_result

    q = _question(QuestionStatus.ASKED)
    result = MeetingResult(
        outcome="decided",
        reason="",
        risk="low",
        risk_reason="",
        proposal=Proposal(decision="Close the PR; replan.", pr_action="close", risk="low"),
    )
    apply_result(q, result, now=T0, run_id="r1", owner_deadline=timedelta(days=3))
    assert q.status is QuestionStatus.DECIDED
    assert q.pr_action == "close"


class _HeadGH(_GH):
    def __init__(self, head: str) -> None:
        super().__init__()
        self.head = head

    def get_pull_request(self, number: int) -> Any:
        return SimpleNamespace(head_sha=self.head)


def test_a_ruling_about_an_older_head_is_asked_again(tmp_path: Path) -> None:
    """Beta design rule 5: a ruling is pinned to the head it was asked about.
    The owner pushed a fix after the escalation; "close" must not close it."""
    q = _question(QuestionStatus.DECIDED, decision="Close the PR.", pr_action="close")
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _HeadGH("bbb2222")

    out = _apply(runs, questions, gh)

    assert out[0].status == "reasked" and "bbb2222"[:7] in out[0].reason
    assert gh.closed == []
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ASKED
    assert "changed after this was decided" in (back.recommendation or "")


def test_a_ruling_at_the_same_head_is_carried_out(tmp_path: Path) -> None:
    q = _question(QuestionStatus.DECIDED, decision="Close the PR.", pr_action="close")
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _HeadGH("aaa1111")
    assert _apply(runs, questions, gh)[0].status == "applied"
    assert gh.closed == [5]


def test_the_owner_picking_the_default_hands_the_pr_to_the_po(tmp_path: Path) -> None:
    """Dec 26, twin #120/#121: the owner picked the default ("the Product
    Owner decides at the deadline"), and the sweep asked them again."""
    from minions.questions.rulings import _UNCLEAR, _defers_to_po

    default = (
        "Nothing merges. The PR stays open, the Product Owner decides at the "
        "deadline what to do with it, and you're told."
    )
    q = QuestionRecord(
        project="twin",
        asker_role="crew",
        asker_agent_id="crew@twin",
        target_role="owner",
        question="PR #120 — changes requested again.",
        default_answer=default,
        answer=default,
        status=QuestionStatus.ANSWERED,
    )
    assert _defers_to_po(q)
    q.status = QuestionStatus.ASKED
    q.recommendation = _UNCLEAR  # an earlier sweep put it back to the owner
    assert _defers_to_po(q)
    q.answer = "another round"
    assert not _defers_to_po(q)


def test_make_the_changes_means_another_round() -> None:
    from minions.questions.rulings import parse_pr_action

    assert parse_pr_action("Make the changes then and merge it then") == "another_round"
    assert parse_pr_action("please fix the comments") == "another_round"
    assert parse_pr_action("leave it, I'll fix it") == "leave"


def test_the_default_answer_goes_to_the_po_judgment(tmp_path: Path) -> None:
    default = "Nothing merges. The PO decides at the deadline."
    q = _question(QuestionStatus.ANSWERED, answer=default, default_answer=default)
    runs, questions, _rec = _setup(tmp_path, q)
    gh = _GH()

    out = _apply(runs, questions, gh)
    assert out[0].status == "waiting"
    after = questions.get(q.id)
    assert after is not None
    assert after.status is QuestionStatus.ASKED and after.authority == "po"
    assert after.decide_at is not None and after.judgment_queued_at is None
    assert gh.comments == [] and gh.closed == []


def test_an_answer_put_back_as_unclear_is_read_again(tmp_path: Path) -> None:
    """Dec 26, AaaG #32: "Make the changes then and merge it then" was put back
    to the owner as unclear before the parser could read it."""
    from minions.questions.rulings import _UNCLEAR, ruling_of

    q = _question(
        QuestionStatus.ASKED,
        answer="Make the changes then and merge it then",
        recommendation=_UNCLEAR,
    )
    assert ruling_of(q) == ("another_round", "owner")
    q.answer = "hmm, not sure"
    assert ruling_of(q) == (None, "")  # still unclear: it waits, no second re-ask


def test_an_owner_instruction_is_another_round_with_their_words(tmp_path: Path) -> None:
    """Dec 26, twin #120: "Security scan is failing so you need to fix that first"."""
    from minions.questions.rulings import parse_owner_answer, parse_pr_action

    words = "Security scan is failing so you need to fix that first"
    assert parse_owner_answer(words) == "another_round"
    assert parse_pr_action(words) is None  # a crew decision doesn't read it so
    assert parse_owner_answer("Closed this one") == "close"
    assert parse_owner_answer("leave it, I'll fix it") == "leave"
    assert parse_owner_answer("looks fine to me") is None

    q = _question(QuestionStatus.ANSWERED, answer=words)
    runs, questions, rec = _setup(tmp_path, q)
    out = _apply(runs, questions, _GH())
    assert out[0].status == "applied" and out[0].action == "another_round"
    after = runs.get(rec.decision_id)
    assert after is not None and after.owner_feedback == words
