"""Repair B round 4 (Dot's hold on #760 at b7bc4a9): recovery and the
owner's experience, as fail-first tests.

1. Hosted recovery is reachable: the hosted repair queue uses the same
   bounded recovery helper as the founder owner sweep, and a settled
   answer that names no action (the producer's own default string) or
   sits on an unbound question is denied with a receipt, so recovery can
   recognise it.
2. Pinned is not current: the Product Owner handoff needs the PR, read now
   on a client scoped to its repository, to still be at the pinned head.
   The capped another-round re-ask is checked before it mutates.
3. A fresh question takes over the hold its denied predecessor's
   escalation created, and only that hold.
4. A close left to the owner is a persisted handoff that the hosted queue
   honours: nothing is asked again until the PR moves.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import (
    MAX_ESCALATION_RECOVERIES,
    EngineerRunRecord,
    EngineerRunStore,
    RulingReceipt,
    owner_handoff_state,
    recover_denied_escalation,
    stamp_escalation_hold,
)
from minions.crews.repair_lease import RepairLeaseStore
from minions.models.question import QuestionStatus
from minions.questions.rulings import apply_pr_rulings
from minions.questions.store import QuestionStore
from minions.questions.view import snapshot_facts
from minions.scheduled.fix_decision import queue_tenant_repairs
from tests.test_hosted_repair_loop import DECISION, OWNER_REVIEW, TENANT, _FakeGH
from tests.test_hosted_repair_loop import _manifest as _hosted_manifest
from tests.test_hosted_repair_loop import _record as _hosted_record
from tests.test_rulings_a3c import _GH, _apply, _question, _scoped_question, _setup

T0 = datetime(2026, 12, 28, 23, 0, tzinfo=UTC)
URL = "https://github.com/duetclaude/wordtally/pull/5"
SCOPE = {
    "related_pr_url": URL,
    "related_pr_repo": "duetclaude/wordtally",
    "related_pr_number": 5,
}
PRODUCER_DEFAULT = (
    "Nothing merges. The PR stays open, the Product Owner decides at the deadline "
    "what to do with it, and you're told."
)


def _own(rec: EngineerRunRecord, qid: Any) -> list[RulingReceipt]:
    return [r for r in rec.ruling_receipts if r.question_id == str(qid)]


# ---- 1. denied answers with no action, and unbound ones, get a receipt -------


def test_the_producer_default_denied_without_a_pin_gets_a_receipt(tmp_path: Path) -> None:
    from minions.scheduled.pr_owner_sweep import _escalation_denied

    q = _question(
        QuestionStatus.ANSWERED,
        answer=PRODUCER_DEFAULT,
        default_answer=PRODUCER_DEFAULT,
        **SCOPE,
    )
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head=None)

    out = _apply(runs, questions, lambda _m: _GH("aaa1111"))

    assert out[0].status == "waiting" and out[0].action is None
    after = runs.get(rec.decision_id)
    assert after is not None
    own = _own(after, q.id)
    assert len(own) == 1 and own[0].result == "denied" and own[0].action is None
    assert _escalation_denied(after) is True
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ANSWERED  # untouched


def test_an_unbound_settled_question_is_denied_with_a_receipt(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.ANSWERED,
        answer=PRODUCER_DEFAULT,
        default_answer=PRODUCER_DEFAULT,
        related_pr_url=None,
        related_pr_repo=None,
        related_pr_number=None,
        blocks=None,
    )
    runs, questions, rec = _setup(tmp_path, q)

    _apply(runs, questions, lambda _m: _GH("aaa1111"))
    _apply(runs, questions, lambda _m: _GH("aaa1111"))  # a second sweep adds nothing

    after = runs.get(rec.decision_id)
    assert after is not None
    own = _own(after, q.id)
    assert len(own) == 1 and own[0].result == "denied"
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ANSWERED


# ---- 2. pinned is not current ----------------------------------------------------


def _bound_default() -> Any:
    return _question(
        QuestionStatus.ANSWERED,
        answer=PRODUCER_DEFAULT,
        default_answer=PRODUCER_DEFAULT,
        **SCOPE,
    )


def test_a_default_is_not_handed_to_the_po_when_the_pr_moved(tmp_path: Path) -> None:
    q = _bound_default()
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")

    out = _apply(runs, questions, lambda _m: _GH("bbb2222"))

    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None
    assert back.status is QuestionStatus.ANSWERED and back.authority != "po"
    after = runs.get(rec.decision_id)
    assert after is not None and _own(after, q.id)[0].result == "denied"


def test_a_default_is_not_handed_to_the_po_on_another_repos_client(tmp_path: Path) -> None:
    q = _bound_default()
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")

    _apply(runs, questions, lambda _m: _GH("aaa1111", repo="someone/else"))

    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ANSWERED


def test_a_default_is_not_handed_to_the_po_when_the_head_is_unreadable(
    tmp_path: Path,
) -> None:
    q = _bound_default()
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _GH("aaa1111")
    gh.raise_on_head = True

    _apply(runs, questions, lambda _m: gh)

    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ANSWERED


def test_a_default_at_the_current_pinned_head_is_still_handed_to_the_po(
    tmp_path: Path,
) -> None:
    q = _bound_default()
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")

    _apply(runs, questions, lambda _m: _GH("aaa1111"))

    back = questions.get(q.id)
    assert back is not None
    assert back.status is QuestionStatus.ASKED and back.authority == "po"


def test_a_capped_another_round_with_a_stale_approval_is_not_reasked(tmp_path: Path) -> None:
    q = _scoped_question("another_round", approval_stale_reason="risk changed")
    runs, questions, rec = _setup(tmp_path, q, rounds_granted_by_crew=1)

    out = _apply(runs, questions, lambda _m: _GH("aaa1111"))

    assert out[0].status == "waiting"
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED  # not re-asked
    after = runs.get(rec.decision_id)
    assert after is not None and _own(after, q.id)[0].result == "denied"


# ---- 3. the fresh question takes over only its predecessor's hold ---------------


def _held(**kw: Any) -> EngineerRunRecord:
    fields: dict[str, Any] = {
        "decision_id": DECISION,
        "project": "wordtally",
        "completed_at": T0,
        "pr_url": URL,
        "pr_number": 5,
        "owner_must_merge": True,
        "owner_must_merge_escalation_id": "q1",
        "escalated_question_id": "q1",
        "escalated_at_head": "aaa1111",
        "ruling_receipts": [
            RulingReceipt(
                question_id="q1",
                result="denied",
                project="wordtally",
                repo="duetclaude/wordtally",
                pr_number=5,
            )
        ],
    }
    fields.update(kw)
    return EngineerRunRecord(**fields)


def test_a_fresh_question_takes_over_its_denied_predecessors_hold() -> None:
    rec = _held()
    assert recover_denied_escalation(rec) == "recovered"
    assert rec.escalated_question_id is None and rec.escalated_at_head is None
    assert rec.owner_must_merge is True  # the hold itself is never cleared here

    assert stamp_escalation_hold(rec, "q2") is True
    assert rec.owner_must_merge_escalation_id == "q2"
    assert rec.escalation_recovered_from is None


def test_an_independent_hold_is_never_taken_over() -> None:
    rec = _held(owner_must_merge_independent=True)
    recover_denied_escalation(rec)
    assert stamp_escalation_hold(rec, "q2") is False
    assert rec.owner_must_merge_escalation_id == "q1"


def test_a_hold_marked_for_another_question_is_never_taken_over() -> None:
    rec = _held(owner_must_merge_escalation_id="q0")
    recover_denied_escalation(rec)
    assert stamp_escalation_hold(rec, "q2") is False
    assert rec.owner_must_merge_escalation_id == "q0"


def test_a_hold_whose_question_was_not_denied_is_never_taken_over() -> None:
    rec = _held(ruling_receipts=[], escalation_recovered_from="q1", escalated_question_id=None)
    assert stamp_escalation_hold(rec, "q2") is False
    assert rec.owner_must_merge_escalation_id == "q1"


def test_a_live_escalation_is_not_recovered() -> None:
    rec = _held(ruling_receipts=[])
    assert recover_denied_escalation(rec) == "none"
    assert rec.escalated_question_id == "q1"


def test_recovery_is_bounded_and_then_hands_the_pr_to_the_owner() -> None:
    rec = _held(escalation_recoveries=MAX_ESCALATION_RECOVERIES)
    assert recover_denied_escalation(rec, now=T0) == "handoff"
    assert rec.owner_action_handoff is not None
    assert rec.owner_action_handoff["head"] == "aaa1111"
    assert owner_handoff_state(rec, "aaa1111") == "active"
    # The owner pushed: the handoff and the count clear.
    assert owner_handoff_state(rec, "ccc3333") == "cleared"
    assert rec.owner_action_handoff is None and rec.escalation_recoveries == 0


# ---- 4 + end to end: the hosted loop -------------------------------------------


def _rulings(runs: EngineerRunStore, questions: QuestionStore, gh: _FakeGH) -> list[Any]:
    return apply_pr_rulings(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _hosted_manifest()},
        questions_store=questions,
        engineer_runs_store=runs,
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        now=T0,
    )


def _queue(
    tmp_path: Path, runs: EngineerRunStore, questions: QuestionStore, gh: _FakeGH
) -> list[Any]:
    return queue_tenant_repairs(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _hosted_manifest()},  # type: ignore[dict-item]
        store=DecisionStore(tmp_path / "dec.json"),
        engineer_runs_store=runs,
        lease_store=RepairLeaseStore(tmp_path / "leases.json"),
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        questions_store=questions,
        now=T0,
    )


def _hosted_escalated(tmp_path: Path) -> tuple[EngineerRunStore, QuestionStore, Any]:
    """A tenant PR at its repair cap, escalated with a question the ruling
    pass will deny (it is another project's), holding the hold its own
    escalation created."""
    runs = EngineerRunStore(tmp_path / "runs.json")
    questions = QuestionStore(tmp_path / "q.json")
    q1 = _question(QuestionStatus.ANSWERED, project="otherproj", answer="Close it.")
    questions.save(q1)
    rec = _hosted_record(
        review_status="changes_requested",
        followup_attempts=3,
        escalated_question_id=str(q1.id),
        escalated_at_head="8ea3daf",
        owner_must_merge=True,
        owner_must_merge_escalation_id=str(q1.id),
    )
    runs.update(rec)
    return runs, questions, q1


def test_hosted_queue_recovers_a_denied_escalation_with_a_fresh_pinned_question(
    tmp_path: Path,
) -> None:
    runs, questions, q1 = _hosted_escalated(tmp_path)
    gh = _FakeGH(reviews=[OWNER_REVIEW])

    _rulings(runs, questions, gh)  # q1 denied, receipt written
    out = _queue(tmp_path, runs, questions, gh)

    assert [o.status for o in out] == ["escalated"]
    after = runs.get(DECISION)
    assert after is not None
    q2 = after.escalated_question_id
    assert q2 is not None and q2 != str(q1.id)
    assert after.escalated_at_head == "8ea3daf"
    # The fresh question took over the hold q1's escalation created.
    assert after.owner_must_merge is True
    assert after.owner_must_merge_escalation_id == q2
    fresh = questions.get(q2)
    assert fresh is not None and fresh.related_pr_url == after.pr_url


def test_hosted_end_to_end_close_is_handed_to_the_owner_once(tmp_path: Path) -> None:
    runs, questions, q1 = _hosted_escalated(tmp_path)
    gh = _FakeGH(reviews=[OWNER_REVIEW])

    _rulings(runs, questions, gh)
    _queue(tmp_path, runs, questions, gh)
    rec = runs.get(DECISION)
    assert rec is not None and rec.escalated_question_id is not None
    # The owner answers the fresh, scoped question: close it.
    q2 = questions.get(rec.escalated_question_id)
    assert q2 is not None
    q2.status = QuestionStatus.ANSWERED
    q2.answer = "Close it."
    q2.approval_revision = snapshot_facts(q2)
    questions.save(q2)

    out = _rulings(runs, questions, gh)
    assert [o.status for o in out] == ["waiting"]
    assert "closing is left to you" in out[0].reason
    rec = runs.get(DECISION)
    assert rec is not None and rec.owner_action_handoff is not None
    assert rec.owner_action_handoff["action"] == "close"
    assert rec.owner_action_handoff["head"] == "8ea3daf"

    # The next passes ask nothing more and queue nothing at this head.
    for _ in range(2):
        again = _queue(tmp_path, runs, questions, gh)
        assert [o.status for o in again] == ["parked"]
        assert "closing is left to you" in (again[0].reason or "")
    assert len(questions.list_all()) == 2
    assert not any("Fix decision filed" in c for c in gh.posted)

    # The owner pushes a new head: the handoff clears and the loop goes on.
    gh.head_sha = "9f00d1e"
    moved = _queue(tmp_path, runs, questions, gh)
    assert [o.status for o in moved] != ["parked"]
    after = runs.get(DECISION)
    assert after is not None and after.owner_action_handoff is None


def test_the_founder_and_hosted_paths_share_one_recovery_helper() -> None:
    import inspect

    from minions.scheduled import fix_decision, pr_owner_sweep

    assert "recover_denied_escalation" in inspect.getsource(fix_decision.queue_tenant_repairs)
    assert "recover_denied_escalation" in inspect.getsource(pr_owner_sweep._process_one)
