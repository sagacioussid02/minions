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

import pytest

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


def test_scoped_close_at_the_equal_pinned_head_is_left_to_the_owner(tmp_path: Path) -> None:
    # Round 3 (Dot): GitHub's close has no expected-head condition, so even
    # an exact-pin close is handed to the owner with the PR named.
    q = _scoped_question("close")
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting" and gh.closed == [] and gh.comments == []
    assert "closing is left to you" in out[0].reason and "aaa1111" in out[0].reason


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


SCOPE = {
    "related_pr_url": "https://github.com/duetclaude/wordtally/pull/5",
    "related_pr_repo": "duetclaude/wordtally",
    "related_pr_number": 5,
}
URL9 = "https://github.com/duetclaude/wordtally/pull/9"
OTHER_PR = {
    "related_pr_url": URL9,
    "related_pr_repo": "duetclaude/wordtally",
    "related_pr_number": 9,
}


def test_same_scope_default_answer_is_still_handed_to_the_po(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer=DEFAULT, default_answer=DEFAULT, **SCOPE)
    runs, questions, _rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None
    assert back.status is QuestionStatus.ASKED and back.authority == "po"


# ---- round 2, point 1: other PRs and terminal questions stay untouched ---------


def test_same_project_question_for_another_pr_is_left_untouched(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer=DEFAULT, default_answer=DEFAULT, **OTHER_PR)
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None
    assert back.status is QuestionStatus.ANSWERED and back.authority == q.authority
    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id == str(q.id)


@pytest.mark.parametrize(
    "status", [QuestionStatus.WITHDRAWN, QuestionStatus.CANCELLED, QuestionStatus.DROPPED]
)
def test_a_terminal_question_for_another_pr_is_not_reopened(
    tmp_path: Path, status: QuestionStatus
) -> None:
    q = _question(status, **OTHER_PR)
    runs, questions, _rec = _setup(tmp_path, q)

    _apply(runs, questions, lambda _m: _GH("aaa1111"))

    back = questions.get(q.id)
    assert back is not None and back.status is status


def test_an_unsettled_bound_question_is_unchanged(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ASKED, **SCOPE)
    runs, questions, _rec = _setup(tmp_path, q)

    out = _apply(runs, questions, lambda _m: _GH("aaa1111"))

    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ASKED


# ---- round 2, point 2: denied paths clear nothing; unbound is unverified --------


def test_foreign_question_with_a_wrong_decision_clears_nothing(tmp_path: Path) -> None:
    from uuid import uuid4

    q = _foreign_answered("Close it.", related_decision_id=uuid4())
    runs, questions, rec = _setup(tmp_path, q, repair_lease_holder="fix_decision")
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting" and gh.closed == []
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id == str(q.id)
    assert after.escalated_at_head == "aaa1111"
    assert after.repair_lease_holder == "fix_decision"


def test_unbound_default_answer_is_not_handed_to_the_po(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer=DEFAULT, default_answer=DEFAULT)
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head=None)

    out = _apply(runs, questions, lambda _m: _GH("aaa1111"))

    assert out[0].status == "waiting" and "read-unverified" in out[0].reason
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ANSWERED


def test_a_denied_question_gets_one_receipt_across_sweeps(tmp_path: Path) -> None:
    q = _foreign_answered("Close it.")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    _apply(runs, questions, lambda _m: gh)
    _apply(runs, questions, lambda _m: gh)

    after = runs.get(rec.decision_id)
    assert after is not None
    assert len([r for r in after.ruling_receipts if r.question_id == str(q.id)]) == 1


# ---- round 2, point 3: the settled approval revision binds the action -----------


def test_a_stale_approval_does_not_close(tmp_path: Path) -> None:
    q = _scoped_question("close", approval_stale_reason="PR scope changed")
    runs, questions, rec = _setup(tmp_path, q, owner_must_merge=True)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and gh.comments == []
    assert out[0].status == "waiting" and "stale" in out[0].reason
    after = runs.get(rec.decision_id)
    assert after is not None and after.owner_must_merge is True


def test_an_approval_for_another_pr_does_not_close(tmp_path: Path) -> None:
    from minions.questions.view import snapshot_facts

    q = _scoped_question("close")
    other = q.model_copy(update=OTHER_PR)
    q.approval_revision = snapshot_facts(other)
    runs, questions, _rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and out[0].status == "waiting"


def test_an_approval_at_another_risk_does_not_close(tmp_path: Path) -> None:
    q = _scoped_question("close")
    q.risk = "high"  # changed after the revision was frozen at "low"
    runs, questions, _rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and "risk" in out[0].reason


def test_a_legacy_question_without_a_revision_does_not_close(tmp_path: Path) -> None:
    q = _scoped_question("close", approval_revision=None)
    runs, questions, _rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and "read-unverified" in out[0].reason


def test_a_denied_question_never_authorizes_later(tmp_path: Path) -> None:
    q = _scoped_question("close", approval_stale_reason="PR scope changed")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")
    _apply(runs, questions, lambda _m: gh)

    # The stale mark is removed but no fresh revision was captured for a
    # new answer: the same question id keeps its denied receipt.
    back = questions.get(q.id)
    assert back is not None
    back.approval_stale_reason = None
    questions.save(back)
    _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None
    own = [r for r in after.ruling_receipts if r.question_id == str(q.id)]
    assert [r.result for r in own] == ["denied"]


# ---- round 2, point 4: the head is re-read just before each effect -------------


class _CloseMovesGH(_GH):
    """The head moves only inside the close call itself (Dot's probe)."""

    def close_pull_request(self, *, number: int) -> None:
        self.head = "bbb2222"
        super().close_pull_request(number=number)


def test_a_close_is_never_attempted_so_a_late_move_cannot_land(tmp_path: Path) -> None:
    q = _scoped_question("close")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _CloseMovesGH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and out[0].status == "waiting"
    after = runs.get(rec.decision_id)
    assert after is not None and after.pr_state == "open"
    own = [r for r in after.ruling_receipts if r.question_id == str(q.id)]
    assert [r.result for r in own] == ["waiting"]


def test_another_round_does_not_override_another_holders_lease(tmp_path: Path) -> None:
    q = _scoped_question("another_round")
    runs, questions, rec = _setup(tmp_path, q, repair_lease_holder="pr_owner_sweep")
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting" and gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.repair_lease_holder == "pr_owner_sweep"
    assert after.followup_attempts == 2 and after.review_round == 3


def test_another_round_does_not_infer_lease_ownership_from_a_name(tmp_path: Path) -> None:
    # Round 3 (Dot): any live lease, even one named like the repair loop's,
    # is never cleared or overridden by a ruling.
    q = _scoped_question("another_round")
    runs, questions, rec = _setup(tmp_path, q, repair_lease_holder="fix_decision")
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.repair_lease_holder == "fix_decision" and after.followup_attempts == 2


def test_another_round_with_no_lease_proceeds(tmp_path: Path) -> None:
    q = _scoped_question("another_round")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "applied"
    after = runs.get(rec.decision_id)
    assert after is not None and after.followup_attempts == 0


# ---- round 3 -------------------------------------------------------------------


def test_a_no_pin_denial_keeps_another_holders_lease(tmp_path: Path) -> None:
    q = _scoped_question("close")
    runs, questions, rec = _setup(
        tmp_path, q, escalated_at_head=None, repair_lease_holder="pr_owner_sweep"
    )

    _apply(runs, questions, lambda _m: _GH("aaa1111"))

    after = runs.get(rec.decision_id)
    assert after is not None and after.repair_lease_holder == "pr_owner_sweep"


def test_a_stale_default_is_not_handed_to_the_po(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.ANSWERED,
        answer=DEFAULT,
        default_answer=DEFAULT,
        approval_stale_reason="PR scope changed",
        **SCOPE,
    )
    runs, questions, _rec = _setup(tmp_path, q)

    out = _apply(runs, questions, lambda _m: _GH("aaa1111"))

    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ANSWERED


def test_an_unpinned_default_is_not_handed_to_the_po(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer=DEFAULT, default_answer=DEFAULT, **SCOPE)
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head=None)

    _apply(runs, questions, lambda _m: _GH("aaa1111"))

    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ANSWERED


def test_a_denied_question_switched_to_the_default_is_not_handed_to_the_po(
    tmp_path: Path,
) -> None:
    q = _scoped_question("merge", approval_stale_reason="risk changed")
    runs, questions, _rec = _setup(tmp_path, q)
    _apply(runs, questions, lambda _m: _GH("aaa1111"))
    back = questions.get(q.id)
    assert back is not None
    back.status = QuestionStatus.ANSWERED
    back.answer = DEFAULT
    back.default_answer = DEFAULT
    back.approval_stale_reason = None
    questions.save(back)

    _apply(runs, questions, lambda _m: _GH("aaa1111"))

    again = questions.get(q.id)
    assert again is not None and again.status is QuestionStatus.ANSWERED


def test_an_approval_for_a_closed_pr_does_not_route(tmp_path: Path) -> None:
    q = _scoped_question("another_round")
    assert q.approval_revision is not None
    q.approval_revision = {**q.approval_revision, "pr_state": "closed"}
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert out[0].status == "waiting" and "closed" in out[0].reason
    after = runs.get(rec.decision_id)
    assert after is not None and after.followup_attempts == 2


def test_a_revision_naming_two_prs_does_not_route(tmp_path: Path) -> None:
    q = _scoped_question("another_round")
    assert q.approval_revision is not None
    q.approval_revision = {**q.approval_revision, "related_pr_url": URL9}
    runs, questions, _rec = _setup(tmp_path, q)

    out = _apply(runs, questions, lambda _m: _GH("aaa1111"))

    assert out[0].status == "waiting" and "two different PRs" in out[0].reason


def test_the_escalation_producer_pins_the_observed_head() -> None:
    from types import SimpleNamespace

    from minions.scheduled.pr_owner_sweep import _observed_head

    gh = _GH("ccc3333")
    assert _observed_head(gh, SimpleNamespace(pr_number=5)) == "ccc3333"
    gh.raise_on_head = True
    assert _observed_head(gh, SimpleNamespace(pr_number=5)) is None


def test_a_denied_escalation_is_recognised_for_a_fresh_question(tmp_path: Path) -> None:
    from minions.scheduled.pr_owner_sweep import _escalation_denied

    q = _foreign_answered("Close it.")
    runs, questions, rec = _setup(tmp_path, q)
    _apply(runs, questions, lambda _m: _GH("aaa1111"))
    after = runs.get(rec.decision_id)
    assert after is not None and _escalation_denied(after) is True
    assert _escalation_denied(rec) is False  # before the ruling pass
