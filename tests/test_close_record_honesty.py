"""The two close records of one sprint say the same true things.

wordtally Sprint 0 (closed Dec 30 03:46Z) showed two gaps:

* owner touches: the floor receipt counted 4 and the lead 0, and none of
  the 4 was the owner's (two Principal Engineer answers, a merge ask the
  Product Owner ruled on and that was then withdrawn, and a withdrawn
  merge prompt). One definition now serves both (``touches.py``).
* order states: the lead's learning facts said "ended as review" for an
  order whose PR merged days before the close, and for one whose PR the
  Product Owner ruled closed. The close record's own PR outcome now wins
  over a task status the PR sync never caught up with.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from minions.learning.sprint_close import sprint_close_fact, sprint_close_record
from minions.models.question import QuestionRecord, QuestionStatus
from minions.models.task import Task
from minions.scheduled.execute_approved import _close_pr_outcomes
from minions.sprint_audit import close_pass as cp
from minions.sprint_audit.lead import owner_touches
from minions.sprint_audit.touches import is_owner_touch
from tests.test_sprint_close_pass import decision, task
from tests.test_sprint_lead import floor


def _q(d: Any, **kw: Any) -> QuestionRecord:
    fields: dict[str, Any] = {
        "project": "wordtally",
        "asker_role": "engineer",
        "asker_agent_id": "engineer@wordtally",
        "target_role": "operator",
        "question": "q?",
        "related_decision_id": d.id,
        "status": QuestionStatus.OPEN,
    }
    fields.update(kw)
    return QuestionRecord(**fields)


def _wordtally_s0(d: Any) -> list[QuestionRecord]:
    """The five records on wordtally Sprint 0, as production has them."""
    return [
        _q(d, target_role="principal_engineer", status=QuestionStatus.ANSWERED,
           answered_by="principal_engineer@wordtally", related_pr_number=5),
        _q(d, target_role="principal_engineer", status=QuestionStatus.ANSWERED,
           answered_by="principal_engineer@wordtally", related_pr_number=5),
        _q(d, status=QuestionStatus.WITHDRAWN, answered_by="product_owner"),
        _q(d, kind="merge_pr", status=QuestionStatus.WITHDRAWN),
        _q(d, kind="sprint_review", status=QuestionStatus.ASKED),
    ]  # fmt: skip


def test_wordtally_s0_floor_and_lead_agree_on_zero_owner_touches() -> None:
    d = decision(0)
    qs = _wordtally_s0(d)
    receipt = cp.owner_touches_for_sprint(decision=d, tasks=[task(d, 5), task(d, 6)], questions=qs)
    assert receipt["total"] == 0 and receipt["answered"] == 0
    assert receipt["crew_questions"] == 5
    assert receipt["counted"] == "sprint_bound_owner_questions"
    lead = owner_touches(floor=floor(merged_prs=(5, 6)), questions=qs)
    assert lead["total"] == 0


def test_a_question_to_the_owner_counts_the_same_on_both_records() -> None:
    d = decision(0)
    asked = _q(d, kind="merge_pr", related_pr_number=6, status=QuestionStatus.ASKED)
    answered = _q(d, related_pr_number=6, status=QuestionStatus.ANSWERED, answered_by="operator")
    qs = [*_wordtally_s0(d), asked, answered]
    receipt = cp.owner_touches_for_sprint(decision=d, tasks=[task(d, 6)], questions=qs)
    assert receipt["total"] == 2 and receipt["answered"] == 1
    lead = owner_touches(floor=floor(merged_prs=(6,)), questions=qs)
    assert lead["total"] == 2 and lead["per_pr"] == {"6": 2}


def test_owner_touch_definition() -> None:
    d = decision(0)
    assert is_owner_touch(_q(d))
    assert is_owner_touch(_q(d, target_role="owner"))
    # The owner answered a question routed elsewhere: still the owner's touch.
    assert is_owner_touch(_q(d, target_role="manager", answered_by="operator"))
    assert not is_owner_touch(_q(d, target_role="principal_engineer"))
    assert not is_owner_touch(_q(d, status=QuestionStatus.WITHDRAWN))
    assert not is_owner_touch(_q(d, status=QuestionStatus.CANCELLED))
    assert not is_owner_touch(_q(d, kind="sprint_review"))


# ---- order states ----------------------------------------------------------------


def _task(status: str, pr: int | None) -> Task:
    return task(decision(0), pr, status=status, title="Fix countWords whitespace miscount")


def test_an_order_whose_pr_merged_before_close_is_merged_not_review() -> None:
    t = _task("review", 6)
    assert sprint_close_fact("wordtally", t) == (
        "wordtally order 'Fix countWords whitespace miscount' ended as review"
    )
    fact = sprint_close_fact("wordtally", t, "merged")
    assert fact == "wordtally order 'Fix countWords whitespace miscount' merged (PR #6)"
    assert sprint_close_record("wordtally", t, "merged").confidence == "high"


def test_an_order_whose_pr_was_closed_reads_closed_without_merging() -> None:
    t = _task("review", 5)
    fact = sprint_close_fact("wordtally", t, "closed")
    assert fact.endswith("closed without merging (PR #5)")
    # A blocked order keeps its block reason; the close does not hide it.
    assert "blocked" in sprint_close_fact("wordtally", _task("blocked", 5), "closed")


def _run(pr: int, state: str, *, tenant: str = "t1", project: str = "demo") -> Any:
    return SimpleNamespace(tenant_id=tenant, project=project, pr_number=pr, pr_state=state)


def test_close_pr_outcomes_reads_the_floor_and_the_pr_sync() -> None:
    d = decision(0)
    t = str(d.tenant_id)
    runs = [
        _run(5, "closed", tenant=t),
        _run(6, "merged", tenant=t),  # merged after close: the floor decides, not the sync
        _run(7, "closed", tenant="another"),  # another tenant's PR 7
        _run(8, "closed", tenant=t, project="other"),
    ]
    assert _close_pr_outcomes(d, [], runs) == {5: "closed"}


def test_the_floors_merged_prs_win_and_are_never_downgraded(monkeypatch: Any) -> None:
    from minions.sprint_audit import lead

    d = decision(0)
    monkeypatch.setattr(
        lead, "floor_result_from_entry", lambda _e: SimpleNamespace(merged_prs=(5, 6))
    )
    entry = SimpleNamespace(decision_id=str(d.id))
    out = _close_pr_outcomes(d, [entry], [_run(5, "closed", tenant=str(d.tenant_id))])
    assert out == {5: "merged", 6: "merged"}
    # Another sprint's floor record is not this sprint's.
    other = SimpleNamespace(decision_id="someone-else")
    assert _close_pr_outcomes(d, [other], []) == {}
