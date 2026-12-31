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

from datetime import UTC, datetime, timedelta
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
        "project": d.project,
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


URL = "https://github.com/acme/demo/pull/"


def _t(d: Any, pr: int, **over: Any) -> Task:
    return task(d, pr, **over).model_copy(update={"pr_url": URL + str(pr)})


def _at(pr: int) -> dict[str, Any]:
    """An exact PR identity on a question."""
    return {
        "related_pr_number": pr,
        "related_pr_url": URL + str(pr),
        "related_pr_repo": "acme/demo",
    }


def test_wordtally_s0_floor_and_lead_agree_on_zero_owner_touches() -> None:
    d = decision(0)
    qs = _wordtally_s0(d)
    receipt = cp.owner_touches_for_sprint(decision=d, tasks=[_t(d, 5), _t(d, 6)], questions=qs)
    assert receipt["total"] == 0 and receipt["answered"] == 0
    # #826 r2 (Dot): each kind counted apart, never by subtraction.
    assert (receipt["crew_questions"], receipt["withdrawn"], receipt["sprint_review"]) == (2, 2, 1)
    assert receipt["counted"] == "sprint_bound_owner_questions"
    lead = owner_touches(floor=floor(merged_prs=(5, 6)), questions=qs)
    assert lead["total"] == 0


def test_a_question_to_the_owner_counts_the_same_on_both_records() -> None:
    d = decision(0)
    asked = _q(d, kind="merge_pr", status=QuestionStatus.ASKED, **_at(6))
    answered = _q(d, status=QuestionStatus.ANSWERED, answered_by="operator", **_at(6))
    unsent = _q(d, **_at(6))  # put to the owner, never delivered
    qs = [*_wordtally_s0(d), asked, answered, unsent]
    receipt = cp.owner_touches_for_sprint(decision=d, tasks=[_t(d, 6)], questions=qs)
    assert (receipt["total"], receipt["answered"], receipt["asked"]) == (2, 1, 1)
    assert receipt["unsent_owner_asks"] == 1
    lead = owner_touches(floor=floor(merged_prs=(6,)), questions=qs)
    assert lead["total"] == 2 and lead["per_pr"] == {"6": 2}


def test_826_r2_binding_is_the_exact_identity_chain() -> None:
    d = decision(0)
    other = decision(1)
    mine = _t(d, 7)
    qs = [
        # Another project's PR #7, no stamp: never this sprint's.
        _q(d, project="go-tally", related_decision_id=None, status=QuestionStatus.ASKED,
           related_pr_number=7, related_pr_url="https://github.com/acme/go-tally/pull/7",
           related_pr_repo="acme/go-tally"),
        # Stamped with another sprint's decision: never rebound by PR number.
        _q(other, status=QuestionStatus.ASKED, **_at(7)),
        # A bare number with no stamp: no identity.
        _q(d, related_decision_id=None, related_pr_number=7, status=QuestionStatus.ASKED),
        # Exact identity, no stamp: binds.
        _q(d, related_decision_id=None, status=QuestionStatus.ASKED, **_at(7)),
    ]  # fmt: skip
    receipt = cp.owner_touches_for_sprint(decision=d, tasks=[mine], questions=qs)
    assert receipt["total"] == 1
    # The lead matches a PR by its canonical URL: /pull/70 is not PR 7.
    seventy = _q(d, status=QuestionStatus.ASKED, related_pr_url=URL + "70")
    assert owner_touches(floor=floor(merged_prs=(7,)), questions=[seventy])["total"] == 0


def test_owner_touch_definition() -> None:
    d = decision(0)
    sent = {"status": QuestionStatus.ASKED}
    assert is_owner_touch(_q(d, **sent))
    assert is_owner_touch(_q(d, target_role="owner", **sent))
    assert is_owner_touch(_q(d, status=QuestionStatus.ESCALATED))
    # The owner answered a question routed elsewhere: still the owner's touch.
    assert is_owner_touch(
        _q(d, target_role="manager", status=QuestionStatus.ANSWERED, answered_by="operator")
    )
    assert not is_owner_touch(_q(d))  # never delivered
    assert not is_owner_touch(_q(d, target_role="principal_engineer", **sent))
    for st in (QuestionStatus.WITHDRAWN, QuestionStatus.CANCELLED, QuestionStatus.DROPPED):
        assert not is_owner_touch(_q(d, status=st))
    assert not is_owner_touch(_q(d, kind="sprint_review", **sent))


def test_826_r2_sprint_review_state_reports_terminal_reality() -> None:
    from minions.sprint_audit.lead import sprint_review_state

    d = decision(0)

    def state(**kw: Any) -> str | None:
        return sprint_review_state(decision=d, questions=[_q(d, kind="sprint_review", **kw)])

    assert state(status=QuestionStatus.ASKED) == "open"
    assert state(status=QuestionStatus.ANSWERED, answered_by="operator") == "answered"
    assert state(status=QuestionStatus.ANSWERED, answered_by="product_owner") == (
        "answered_not_by_owner"
    )
    for st in ("withdrawn", "cancelled", "decided", "dropped"):
        assert state(status=QuestionStatus(st)) == st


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


def _run(
    d: Any,
    pr: int,
    state: str,
    *,
    tenant: str | None = None,
    project: str = "demo",
    url: str | None = None,
    task_id: str | None = None,
    seen: Any = None,
    decision_id: str | None = None,
) -> Any:
    return SimpleNamespace(
        tenant_id=str(d.tenant_id) if tenant is None else tenant, project=project,
        decision_id=decision_id or str(d.id), task_id=task_id, pr_number=pr,
        pr_url=url or URL + str(pr), pr_state=state, last_synced_at=seen or CLOSE,
    )  # fmt: skip


CLOSE = datetime(2026, 12, 30, 3, 46, tzinfo=UTC)


def _terminal(d: Any, merged: list[tuple[Task, int]] = (), **over: Any) -> Any:  # type: ignore[assignment]
    base: dict[str, Any] = {
        "id": "t", "tenant_id": str(d.tenant_id or ""), "project": d.project,
        "decision_id": str(d.id), "cutoff": CLOSE,
        "prs": [{"pr_number": n} for _t, n in merged],
        "per_order": [
            {"task_id": str(t.id), "pr_number": n, "pr_url": t.pr_url} for t, n in merged
        ],
    }  # fmt: skip
    base.update(over)
    return cp.TerminalReceipt(**base)


def test_close_pr_outcomes_reads_the_terminal_receipt_and_the_pr_sync() -> None:
    d = decision(0)
    tasks = [_t(d, 5), _t(d, 6), _t(d, 7), _t(d, 8)]
    runs = [
        _run(d, 5, "closed", task_id=str(tasks[0].id)),
        _run(d, 5, "closed"),  # #826 r4: a run with no task binding proves nothing
        _run(d, 6, "merged"),  # merged after close: the receipt decides, not the sync
        _run(d, 7, "closed", tenant="another"),  # another tenant's PR 7
        _run(d, 8, "closed", project="other"),
    ]
    out = _close_pr_outcomes(d, _terminal(d), runs, tasks)
    assert out == {str(tasks[0].id): "closed"}
    # With no frozen receipt nothing is known.
    assert _close_pr_outcomes(d, None, runs, tasks) == {}


def test_826_r2_only_this_orders_own_run_observed_by_the_close_counts() -> None:
    d = decision(0)
    t = _t(d, 5)
    runs = [
        _run(d, 5, "closed", decision_id="another-sprint"),  # another sprint's run
        _run(d, 5, "closed", url="https://github.com/acme/elsewhere/pull/5"),  # wrong repo
        _run(d, 5, "closed", seen=CLOSE + timedelta(days=7)),  # observed a week later
        _run(d, 5, "closed", task_id="another-task"),
    ]
    assert _close_pr_outcomes(d, _terminal(d), runs, [t]) == {}
    # A done order with no PR gets no outcome, and done is not a merge.
    bare = task(d, None, status="done")
    assert _close_pr_outcomes(d, _terminal(d), runs, [bare]) == {}
    fact = sprint_close_fact("demo", bare)
    assert "merged" not in fact.replace("merge not recorded", "") and "merge not recorded" in fact
    assert sprint_close_record("demo", bare).confidence == "medium"


def test_826_r3_merged_only_from_the_receipts_own_order_and_number() -> None:
    d = decision(0)
    a, b = _t(d, 5), _t(d, 6)
    out = _close_pr_outcomes(d, _terminal(d, [(a, 5), (b, 6)]), [_run(d, 5, "closed")], [a, b])
    assert out == {str(a.id): "merged", str(b.id): "merged"}
    # Another sprint's receipt, or a receipt that ties PR 6 to another order.
    other = _terminal(d, [(a, 5)], decision_id="someone-else")
    assert _close_pr_outcomes(d, other, [], [a, b]) == {}
    stray = _terminal(d, [(a, 6)])  # counts PR 6, but under order a
    assert _close_pr_outcomes(d, stray, [], [a, b]) == {}
    # Two orders on acme/demo#7 and acme/other#7: the receipt can't tell them apart.
    x = _t(d, 7)
    y = task(d, 7).model_copy(update={"pr_url": "https://github.com/acme/other/pull/7"})
    both = _terminal(d, [(x, 7), (y, 7)])
    assert _close_pr_outcomes(d, both, [], [x, y]) == {}


def test_826_r3_the_lead_counts_a_pr_only_in_the_tasks_own_repo() -> None:
    d = decision(0)
    mine = _t(d, 7)
    q_other = _q(d, status=QuestionStatus.ASKED, related_pr_number=7,
                 related_pr_url="https://github.com/acme/other/pull/7")  # fmt: skip
    q_mine = _q(d, status=QuestionStatus.ASKED, **_at(7))
    got = owner_touches(floor=floor(merged_prs=(7,)), questions=[q_other, q_mine], tasks=[mine])
    assert got["per_pr"] == {"7": 1}


def test_826_r4_the_receipts_frozen_pr_identity_and_kind_decide() -> None:
    d = decision(0)
    t = _t(d, 7)
    receipt = _terminal(d, [(t, 7)])
    assert _close_pr_outcomes(d, receipt, [], [t]) == {str(t.id): "merged"}
    # The task's projection was corrected to another repo after the close:
    # the frozen receipt names acme/demo#7, so the order is unknown.
    moved = t.model_copy(update={"pr_url": "https://github.com/acme/other/pull/7"})
    assert _close_pr_outcomes(d, receipt, [], [moved]) == {}
    # A receipt written without the order's PR URL proves no repo.
    legacy = _terminal(
        d, per_order=[{"task_id": str(t.id), "pr_number": 7}], prs=[{"pr_number": 7}]
    )
    assert _close_pr_outcomes(d, legacy, [], [t]) == {}
    # An unverified or legacy-backfill receipt says nothing, even with a
    # closed run bound to the task.
    run = _run(d, 7, "closed", task_id=str(t.id))
    for kind in ("unverified", "legacy_backfill"):
        assert _close_pr_outcomes(d, _terminal(d, kind=kind), [run], [t]) == {}
    assert _close_pr_outcomes(d, _terminal(d), [run], [t]) == {str(t.id): "closed"}


def test_826_r4_a_stamped_repo_must_agree_with_the_url() -> None:
    d = decision(0)
    mine = _t(d, 7)
    liar = _q(d, status=QuestionStatus.ASKED, related_pr_number=7,
              related_pr_url=URL + "7", related_pr_repo="acme/other")  # fmt: skip
    got = owner_touches(floor=floor(merged_prs=(7,)), questions=[liar], tasks=[mine])
    assert got["per_pr"] == {"7": 0}


def test_826_r4_per_order_freezes_the_pr_url() -> None:
    from minions.sprint_audit.rules import SprintPR

    d = decision(0)
    t = _t(d, 7)
    rows = cp.per_order_report(
        decision=d, tasks=[t], prs=[SprintPR(number=7, merged=True, files=(), task_id=str(t.id))]
    )
    assert rows[0]["pr_url"] == URL + "7"


def test_826_r5_the_latest_observation_by_the_cutoff_decides() -> None:
    d = decision(0)
    t = _t(d, 5)
    tid = str(t.id)
    closed_early = _run(d, 5, "closed", task_id=tid, seen=CLOSE - timedelta(hours=2))
    reopened = _run(d, 5, "open", task_id=tid, seen=CLOSE - timedelta(minutes=5))
    # Closed, then reopened before the close: not "closed".
    assert _close_pr_outcomes(d, _terminal(d), [closed_early, reopened], [t]) == {}
    assert _close_pr_outcomes(d, _terminal(d), [reopened, closed_early], [t]) == {}
    # Two observations at the same time that disagree: unknown.
    tie = _run(d, 5, "open", task_id=tid, seen=CLOSE - timedelta(hours=2))
    assert _close_pr_outcomes(d, _terminal(d), [closed_early, tie], [t]) == {}
    # Reopened, then closed again before the close: "closed".
    closed_late = _run(d, 5, "closed", task_id=tid, seen=CLOSE - timedelta(minutes=1))
    assert _close_pr_outcomes(d, _terminal(d), [reopened, closed_late], [t]) == {tid: "closed"}
