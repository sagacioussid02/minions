"""Delivery floor accounting (delivery-floor-owner-feedback task 2, D2/D3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from minions.activity import ActivityEntry
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord, QuestionStatus
from minions.sprint_audit.floor import (
    EVENT,
    PrSignals,
    answer_waives,
    compute_floor,
    evaluate_floors,
    floor_target,
    merge_ask_delivered,
    verdict_from_ledger,
    waiver_reason,
    work_order_checks_pass,
)
from minions.sprint_audit.rules import PrFile, SprintPR
from minions.sprints.window import SprintWindow

T = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


def history_for(records: list[ActivityEntry]) -> Any:
    """The ``floor_history`` seam over a test's shared record list: the
    records for one decision, oldest first, as the activity store reads."""
    return lambda decision_id: [e for e in records if e.decision_id == str(decision_id)]


CODE = (PrFile("src/a.py", 40, 2, "@@\n+x"),)
TINY = (PrFile("src/a.py", 1, 0, "@@\n+x"),)


def decision(n: int, project: str = "demo") -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project=project, title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=DecisionStatus.EXECUTED, sprint_number=n,
        tenant_id=T, proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=NOW + timedelta(days=n),
    )  # fmt: skip


from minions.models.task import Task  # noqa: E402


def task(d: Decision, pr: int | None, checks: int = 0) -> Task:
    payload: dict[str, Any] = {}
    if checks:
        payload["work_order"] = {
            "checks": [{"kind": "exports", "arg": f"X{i}"} for i in range(checks)]
        }
    return Task(
        decision_id=d.id, project=d.project, category="feature", title="t", description="d",
        owner_role="engineer", status="review", pr_number=pr,
        pr_url=f"https://github.com/o/r/pull/{pr}" if pr else None, payload=payload,
    )  # fmt: skip


def verdict(**gates: bool) -> SimpleNamespace:
    base = {"ci": True, "reviewers_on_sha": True, "secret_scan": True}
    base.update(gates)
    return SimpleNamespace(gates=[SimpleNamespace(name=k, passed=v) for k, v in base.items()])


def merge_ask_q(pr: int, **kw: Any) -> QuestionRecord:
    fields: dict[str, Any] = {
        "project": "demo",
        "asker_role": "crew",
        "asker_agent_id": "crew@demo",
        "target_role": "operator",
        "question": "merge?",
        "kind": "merge_pr",
        "related_pr_number": pr,
        "related_pr_url": f"https://github.com/o/r/pull/{pr}",
        "status": QuestionStatus.ASKED,
        "asked_at": NOW,
    }
    fields.update(kw)
    return QuestionRecord(**fields)


def ready_signals(**over: Any) -> PrSignals:
    base: dict[str, Any] = {"verdict": verdict(), "checks_pass": True, "ask_delivered": True}
    base.update(over)
    return PrSignals(**base)


def compute(
    tasks: list[Task], prs: list[SprintPR], signals: dict[int, PrSignals], **kw: Any
) -> Any:
    d = kw.pop("decision", None) or decision(2)
    base: dict[str, Any] = {
        "tasks": tasks,
        "prs": prs,
        "signals": signals,
        "questions": [],
        "decision_id": d.id,
        "is_first_sprint": False,
        "crew_merging": False,
    }
    base.update(kw)
    return compute_floor(**base)


def test_ready_requires_every_signal() -> None:
    d = decision(2)
    t = task(d, 7)
    pr = SprintPR(7, False, CODE, str(t.id))
    r = compute([t], [pr], {7: ready_signals()})
    assert (r.crew_ready, r.merged, r.waiting_on_owner) == (1, 0, 1)

    for broken in (
        ready_signals(verdict=verdict(ci=False)),
        ready_signals(verdict=SimpleNamespace(gates=[])),  # gates unread
        ready_signals(verdict=None),  # no verdict recorded for the head
        ready_signals(checks_pass=False),
        ready_signals(checks_pass=None),  # checks unread: fail closed
        ready_signals(ask_delivered=False),
    ):
        r = compute([t], [pr], {7: broken})
        assert r.crew_ready == 0, broken
    # No signal entry at all is also not ready.
    assert compute([t], [pr], {}).crew_ready == 0


def test_merged_counts_and_trivial_counts_neither() -> None:
    d = decision(2)
    t1, t2 = task(d, 7), task(d, 8)
    prs = [SprintPR(7, True, CODE, str(t1.id)), SprintPR(8, True, TINY, str(t2.id))]
    # The merged PR's PR-time checks passed (its signal says so).
    r = compute([t1, t2], prs, {7: ready_signals(), 8: ready_signals()})
    assert (r.crew_ready, r.merged, r.waiting_on_owner) == (1, 1, 0)


def test_merged_pr_with_failed_or_unread_pr_time_checks_not_counted() -> None:
    # Red-team hole 3a: a PR the crew merged after failing its PR-time
    # work-order checks must not count toward the floor — and neither
    # must one whose check outcome cannot be read.
    d = decision(2)
    t = task(d, 7, checks=1)
    pr = SprintPR(7, True, CODE, str(t.id))
    for sig in (
        ready_signals(checks_pass=False),  # a recorded check failed
        ready_signals(checks_pass=None),  # checks unread: never counts
    ):
        r = compute([t], [pr], {7: sig}, crew_merging=True)
        assert (r.crew_ready, r.merged) == (0, 0), sig
        assert r.verdict == "below_floor"
    # No signal entry at all: also not counted.
    r = compute([t], [pr], {}, crew_merging=True)
    assert (r.crew_ready, r.merged) == (0, 0)


def test_merged_pr_removed_after_post_merge_failure_record() -> None:
    # Red-team hole 3b: the post-merge sweep's work_order_check_failed
    # record (a failure Decision + activity record, stamped on the run)
    # removes a merged PR that was counted.
    from minions.sprint_audit.floor import work_order_post_merge_failed

    d = decision(2)
    t = task(d, 7, checks=1)
    pr = SprintPR(7, True, CODE, str(t.id))
    r = compute([t], [pr], {7: ready_signals()}, crew_merging=True)
    assert (r.crew_ready, r.merged) == (1, 1)
    r = compute([t], [pr], {7: ready_signals(post_merge_failed=True)}, crew_merging=True)
    assert (r.crew_ready, r.merged) == (0, 0)
    assert r.verdict == "below_floor"
    # The run stamps the post-merge sweep leaves are that record.
    failed_run = SimpleNamespace(
        work_order_failure_decision_id="dec-1", work_order_checked_key="sha:failed"
    )
    assert work_order_post_merge_failed(failed_run) is True
    assert work_order_post_merge_failed(
        SimpleNamespace(work_order_failure_decision_id="dec-1", work_order_checked_key=None)
    )
    assert work_order_post_merge_failed(
        SimpleNamespace(work_order_failure_decision_id=None, work_order_checked_key="sha:failed")
    )
    passed_run = SimpleNamespace(
        work_order_failure_decision_id=None, work_order_checked_key="sha:pass"
    )
    assert work_order_post_merge_failed(passed_run) is False
    assert work_order_post_merge_failed(None) is False


def test_zero_check_order_does_not_count_as_checks_passed() -> None:
    # Red-team hole 3c: a work order with zero checks passed nothing —
    # "nothing to fail" must not count as crew_ready.
    d = decision(2)
    t = task(d, 7)
    t.payload["work_order"] = {"checks": []}
    assert work_order_checks_pass(t, None) is not True
    assert work_order_checks_pass(t, SimpleNamespace(work_order_check_results=[])) is not True
    # Through the floor computation: the PR is not crew-ready.
    pr = SprintPR(7, False, CODE, str(t.id))
    sig = ready_signals(checks_pass=work_order_checks_pass(t, None))
    r = compute([t], [pr], {7: sig})
    assert r.crew_ready == 0
    # A task with no work order at all still has nothing to fail.
    assert work_order_checks_pass(task(d, 8), None) is True


def test_sentry_incident_task_keeps_legacy_floor_treatment_pin() -> None:
    # DELIBERATE PIN (Claude re-check 16b4715d — do not "fix" casually):
    # src/minions/sentry/incidents.py builds its Task WITHOUT a
    # payload["work_order"] key (payload carries only the incident
    # fields below), so in the floor computation it keeps the legacy
    # "nothing to fail" treatment — work_order_checks_pass returns
    # True — that #663 deliberately ended for stamped (work-order)
    # tasks. This test pins that current behavior exactly as the
    # incident task is shaped today; if incidents.py starts stamping
    # a work order, or the floor's no-work-order branch changes, this
    # pin is supposed to trip so the change is made deliberately.
    d = decision(2)
    incident_task = Task(
        decision_id=d.id,
        project=d.project,
        category="bug",
        title="Site Sentry: /health failing",
        description="Site Sentry incident: /health returns 500, expected 200.",
        acceptance_criteria="The /health check passes on the production URL.",
        owner_role="engineer",
        estimated_effort="s",
        status="queued",
        payload={
            "site_incident_id": "11111111-2222-3333-4444-555555555555",
            "check_path": "/health",
            "url": "https://example.com",
        },
    )  # fmt: skip
    assert "work_order" not in incident_task.payload
    # Legacy outcome at the signal: nothing to fail counts as passing.
    assert work_order_checks_pass(incident_task, None) is True
    # And through the floor computation: its PR counts as crew-ready.
    pr = SprintPR(7, False, CODE, str(incident_task.id))
    sig = ready_signals(checks_pass=work_order_checks_pass(incident_task, None))
    r = compute([incident_task], [pr], {7: sig})
    assert r.crew_ready == 1


def test_sweep_merged_counts_only_with_checks_passed_then_removed_on_post_merge_failure() -> None:
    # End to end through evaluate_floors: the run record is the signal
    # source for both the PR-time outcome and the post-merge failure.
    d = decision(1)
    t = task(d, 7, checks=1)
    records: list[ActivityEntry] = []
    saved: list[QuestionRecord] = []
    window = SprintWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    run = SimpleNamespace(
        work_order_check_results=["exports X0: pass — ok"],
        work_order_failure_decision_id=None,
        work_order_checked_key=None,
    )

    def sweep() -> list[Any]:
        return evaluate_floors(
            decisions=[d],
            tasks_for=lambda _d: [t],
            github_for=lambda _d: GH({7: (True, "abc123")}),
            questions=[],
            save_question=saved.append,
            run_for=lambda _t: run,
            verdict_for=lambda _d, _n, _h: verdict(),
            crew_merging_for=lambda _d: True,
            is_closed=lambda _d, _t: False,
            window_for=lambda _d: window,
            floor_history=history_for(records),
            record=records.append,
            now=NOW,
        )

    results = sweep()
    assert (results[0].merged, results[0].verdict) == (1, "met")
    # The PR-time check line turns to a fail: the merged PR stops counting.
    run.work_order_check_results = ["exports X0: fail — missing"]
    results = sweep()
    assert (results[0].merged, results[0].verdict) == (0, "below_floor")
    # Checks pass again at PR time, but the post-merge re-check failed
    # and stamped the run: the PR is removed again.
    run.work_order_check_results = ["exports X0: pass — ok"]
    run.work_order_failure_decision_id = "dec-9"
    run.work_order_checked_key = "merge-sha:failed"
    results = sweep()
    assert (results[0].merged, results[0].verdict) == (0, "below_floor")


def test_target_first_sprint_one_then_two() -> None:
    assert floor_target(True) == 1
    assert floor_target(False) == 2
    d = decision(1)
    t = task(d, 7)
    pr = SprintPR(7, False, CODE, str(t.id))
    r = compute([t], [pr], {7: ready_signals()}, decision=d, is_first_sprint=True)
    assert r.target == 1 and r.verdict == "met"
    r = compute([t], [pr], {7: ready_signals()}, decision=d, is_first_sprint=False)
    assert r.target == 2 and r.verdict == "below_floor"


def test_basis_flips_to_merged_when_crew_merging_on() -> None:
    d = decision(2)
    t1, t2 = task(d, 7), task(d, 8)
    prs = [SprintPR(7, False, CODE, str(t1.id)), SprintPR(8, True, CODE, str(t2.id))]
    sig = {7: ready_signals(), 8: ready_signals()}
    r = compute([t1, t2], prs, sig, crew_merging=True)
    assert r.basis == "merged" and r.verdict == "below_floor"  # 1 merged of 2
    r = compute([t1, t2], prs, sig, crew_merging=False)
    assert r.basis == "crew_ready" and r.verdict == "met"  # 2 ready of 2
    # Unknown consent never flips the basis.
    assert compute([t1, t2], prs, sig, crew_merging=None).basis == "crew_ready"


def waiver_q(d: Decision, **kw: Any) -> QuestionRecord:
    fields: dict[str, Any] = {
        "project": "demo",
        "asker_role": "crew",
        "asker_agent_id": "crew@demo",
        "target_role": "operator",
        "question": "waive?",
        "kind": "floor_waiver",
        "related_decision_id": d.id,
        "status": QuestionStatus.ANSWERED,
        "answer": "Waive: the owner was away that week.",
        "answered_by": "operator",
        "answered_at": NOW,
    }
    fields.update(kw)
    return QuestionRecord(**fields)


def test_waiver_only_from_the_owners_affirmative_answer() -> None:
    d = decision(2)
    assert waiver_reason([waiver_q(d)], d.id) == "the owner was away that week."
    # A PO-judged answer is DECIDED with the PO as answered_by: never a waiver.
    assert waiver_reason([waiver_q(d, answered_by="product_owner")], d.id) is None
    assert (
        waiver_reason([waiver_q(d, status=QuestionStatus.DECIDED, answered_by="operator")], d.id)
        is None
    )
    # The owner declining, or nobody answering, is not a waiver.
    assert waiver_reason([waiver_q(d, answer="No — ship it next sprint instead.")], d.id) is None
    assert waiver_reason([waiver_q(d, answer="Do not waive this.")], d.id) is None
    assert waiver_reason([waiver_q(d, status=QuestionStatus.ASKED, answer=None)], d.id) is None
    # And the verdict follows.
    t = task(d, 7)
    r = compute([t], [SprintPR(7, False, CODE, str(t.id))], {}, questions=[waiver_q(d)], decision=d)
    assert r.verdict == "waived" and r.waiver_reason is not None


def test_answer_waives_parsing() -> None:
    # Only the explicit Waive choice, at the start of the answer, waives.
    assert answer_waives("Waive: holidays")
    assert answer_waives("Waive — holidays")
    assert not answer_waives("yes, waive")
    assert not answer_waives("Do not waive")
    assert not answer_waives("Don't waive: replan it")
    assert not answer_waives("No")
    assert not answer_waives("")
    assert not answer_waives(None)


def test_waiver_free_text_instructions_never_waive() -> None:
    # Red-team hole 4: answers the old question wording invited — a
    # "yes"/"ok" plus an instruction to do other work — waived by accident.
    d = decision(2)
    for text in (
        "Yes, have them redo FormatMoney first",
        "ok but replan the CI item",
        "Yes",
        "ok",
        "Approved, ship the rest instead",
    ):
        assert not answer_waives(text), text
        assert waiver_reason([waiver_q(d, answer=text)], d.id) is None, text
    t = task(d, 7)
    r = compute(
        [t],
        [SprintPR(7, False, CODE, str(t.id))],
        {},
        questions=[waiver_q(d, answer="Yes, have them redo FormatMoney first")],
        decision=d,
    )
    assert r.verdict == "below_floor" and r.waiver_reason is None


def test_waiver_explicit_choices() -> None:
    d = decision(2)
    # Explicit Waive with a reason waives; the reason is the separate field.
    q = waiver_q(d, answer="Waive: the owner was away that week.")
    assert waiver_reason([q], d.id) == "the owner was away that week."
    # Explicit Don't waive does not, whatever follows it.
    q = waiver_q(d, answer="Don't waive: replan the CI item instead.")
    assert waiver_reason([q], d.id) is None
    q = waiver_q(d, answer="Do not waive — ship it next sprint.")
    assert waiver_reason([q], d.id) is None


def test_waiver_pinned_revision_wins_over_free_text() -> None:
    # The choice parsed at answer time (approval_revision) is what the
    # floor reads; the raw answer text alone is never re-interpreted.
    d = decision(2)
    q = waiver_q(
        d,
        answer="redo FormatMoney first",
        approval_revision={"choice": "waive", "reason": "owner away"},
    )
    assert waiver_reason([q], d.id) == "owner away"
    q = waiver_q(
        d,
        answer="Waive: holidays",
        approval_revision={"choice": "dont_waive", "reason": "replan instead"},
    )
    assert waiver_reason([q], d.id) is None


def test_answer_question_pins_the_floor_waiver_choice(tmp_path: Any) -> None:
    # answer_question parses a floor_waiver answer ONCE into the pinned
    # approval_revision shape, exactly as it does for sprint_review.
    from minions.questions.service import answer_question
    from minions.questions.store import QuestionStore

    store = QuestionStore(tmp_path / "questions.json")
    d = decision(2)
    q = waiver_q(d, status=QuestionStatus.OPEN, answer=None, answered_by=None, answered_at=None)
    store.save(q)
    answered = answer_question(
        q.id, store=store, answer="Yes, have them redo FormatMoney first", answered_by="operator"
    )
    assert answered.approval_revision == {"choice": None, "reason": ""}
    assert waiver_reason([answered], d.id) is None

    q2 = waiver_q(d, status=QuestionStatus.OPEN, answer=None, answered_by=None, answered_at=None)
    store.save(q2)
    answered2 = answer_question(
        q2.id, store=store, answer="Waive: owner was away", answered_by="operator"
    )
    assert answered2.approval_revision == {"choice": "waive", "reason": "owner was away"}
    assert waiver_reason([answered2], d.id) == "owner was away"


def test_work_order_checks_pass_reads_the_run_record() -> None:
    d = decision(2)
    t = task(d, 7, checks=2)
    run = SimpleNamespace(
        work_order_check_results=[
            "exports X0: pass — ok",
            "exports X1: pass — ok",
        ]
    )
    assert work_order_checks_pass(t, run) is True
    failed = SimpleNamespace(
        work_order_check_results=[
            "exports X0: pass — ok",
            "exports X1: fail — missing",
        ]
    )
    assert work_order_checks_pass(t, failed) is False
    unknown = SimpleNamespace(
        work_order_check_results=[
            "exports X0: pass — ok",
            "exports X1: unknown — no record",
        ]
    )
    assert work_order_checks_pass(t, unknown) is False
    # Checks exist but nothing (or too little) was recorded: unread.
    assert work_order_checks_pass(t, None) is None
    assert work_order_checks_pass(t, SimpleNamespace(work_order_check_results=[])) is None
    # A task with no work-order checks has nothing to fail.
    assert work_order_checks_pass(task(d, 7), None) is True


def test_merge_ask_delivered_states() -> None:
    assert merge_ask_delivered([merge_ask_q(7)], 7, "https://github.com/o/r/pull/7")
    # Filed but never sent by the sweep: not delivered.
    assert not merge_ask_delivered(
        [merge_ask_q(7, status=QuestionStatus.OPEN, asked_at=None)],
        7,
        "https://github.com/o/r/pull/7",
    )
    # Withdrawn: the approval it reported no longer holds.
    assert not merge_ask_delivered(
        [merge_ask_q(7, status=QuestionStatus.WITHDRAWN)], 7, "https://github.com/o/r/pull/7"
    )
    assert not merge_ask_delivered([merge_ask_q(8)], 7, "https://github.com/o/r/pull/7")


def test_verdict_from_ledger_matches_head() -> None:
    def entry(head: str, gates: list[dict[str, Any]], at: datetime) -> ActivityEntry:
        return ActivityEntry(
            timestamp=at,
            event="autonomous_action",
            run_id="x",
            crew="autonomy",
            project="demo",
            decision_id="d",
            agents=(),
            tenant_id=T,
            extra={"pr_number": 7, "head_sha": head, "gates": gates},
        )

    gates = [{"gate": "ci", "passed": True}, {"gate": "reviewers_on_sha", "passed": True},
             {"gate": "secret_scan", "passed": True}]  # fmt: skip
    v = verdict_from_ledger([entry("abc123", gates, NOW)], 7, "abc123")
    assert v is not None and len(v.gates) == 3 and v.gates[0].name == "ci"
    # A verdict for an older head does not cover the current one.
    assert verdict_from_ledger([entry("old999", gates, NOW)], 7, "abc123") is None
    assert verdict_from_ledger([], 7, "abc123") is None
    assert verdict_from_ledger([entry("abc123", gates, NOW)], 7, None) is None


class GH:
    def __init__(self, prs: dict[int, tuple[bool, str]]) -> None:
        self.prs = prs

    def get_pull_request(self, n: int) -> Any:
        merged, head = self.prs[n]
        return SimpleNamespace(merged=merged, head_sha=head)

    def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return [{"filename": "src/a.py", "additions": 40, "deletions": 2, "patch": "@@\n+x"}]


def test_sweep_records_once_and_files_one_waiver_on_below_floor_close() -> None:
    d = decision(1)
    t = task(d, 7)
    records: list[ActivityEntry] = []
    saved: list[QuestionRecord] = []
    qs: list[QuestionRecord] = []

    def sweep(closed: bool, window: SprintWindow) -> list[Any]:
        return evaluate_floors(
            decisions=[d],
            tasks_for=lambda _d: [t],
            github_for=lambda _d: GH({7: (False, "abc123")}),
            questions=qs,
            save_question=lambda q: (saved.append(q), qs.append(q)),
            run_for=lambda _t: None,
            verdict_for=lambda _d, _n, _h: verdict(),
            crew_merging_for=lambda _d: False,
            is_closed=lambda _d, _t: closed,
            window_for=lambda _d: window,
            floor_history=history_for(records),
            record=records.append,
            now=NOW,
        )

    open_window = SprintWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    # In-window, not closed: evaluated and recorded, no waiver question.
    # (The PR's merge ask was never delivered, so it is not crew-ready.)
    results = sweep(False, open_window)
    assert len(results) == 1 and results[0].verdict == "below_floor"
    assert [e.event for e in records] == [EVENT]
    assert saved == []

    # Closed below floor, twice: the first close writes ONE more record —
    # ``closed`` is in the comparison tuple, so the closed=true state must
    # not be lost to the in-window record — the second close writes
    # nothing, and exactly one waiver question is ever filed — plus the
    # one sprint_review ask every closed sprint files (delivery-floor D5).
    ended = SprintWindow(NOW - timedelta(hours=2), NOW - timedelta(hours=1))
    sweep(True, ended)
    sweep(True, ended)
    assert len(records) == 2
    assert records[1].run_id == f"sprint-floor-{d.id}-1"
    assert records[1].extra is not None and records[1].extra["closed"] is True
    assert len(saved) == 2
    assert len([q for q in saved if q.kind == "sprint_review"]) == 1
    waiver = next(q for q in saved if q.kind == "floor_waiver")
    assert waiver.related_decision_id == d.id
    assert "below its delivery floor" in waiver.question
    assert "0 crew-ready of a target of 1" in waiver.question


def test_sweep_idempotent_records_across_runs() -> None:
    d = decision(1)
    t = task(d, 7)
    records: list[ActivityEntry] = []
    saved: list[QuestionRecord] = []
    qs: list[QuestionRecord] = [merge_ask_q(7)]
    window = SprintWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    for _ in range(2):
        evaluate_floors(
            decisions=[d],
            tasks_for=lambda _d: [t],
            github_for=lambda _d: GH({7: (False, "abc123")}),
            questions=qs,
            save_question=saved.append,
            run_for=lambda _t: None,
            verdict_for=lambda _d, _n, _h: verdict(),
            crew_merging_for=lambda _d: False,
            is_closed=lambda _d, _t: False,
            window_for=lambda _d: window,
            floor_history=history_for(records),
            record=records.append,
            now=NOW,
        )
    assert len(records) == 1  # unchanged floor state: nothing written twice
    assert records[0].run_id == f"sprint-floor-{d.id}-0"
    assert records[0].extra is not None
    assert records[0].extra["crew_ready"] == 1 and records[0].extra["target"] == 1
    assert saved == []  # met, and not closed: no waiver ask


def test_run_id_is_the_prior_record_count() -> None:
    from minions.sprint_audit.floor import run_id_for

    # 0-based sequence: the first record for a decision is -0, and every
    # later record takes the count of the ones before it — ids never
    # repeat within a sprint, whatever the floor state does.
    assert run_id_for("d1", 0) == "sprint-floor-d1-0"
    assert run_id_for("d1", 1) == "sprint-floor-d1-1"
    assert run_id_for("d1", 2) != run_id_for("d1", 0)


def test_floor_tuple_covers_basis_closed_and_waiver() -> None:
    from minions.sprint_audit.floor import FloorResult, floor_entry, floor_tuple, floor_tuple_of

    base = FloorResult(crew_ready=2, merged=0, waiting_on_owner=2, target=2,
                       basis="crew_ready", verdict="below_floor")  # fmt: skip
    entry = floor_entry(
        base, tenant_id=T, project="demo", decision_id="d1", sprint_number=2,
        closed=False, sequence=0, now=NOW,
    )  # fmt: skip
    # A stored record round-trips to the same tuple it was written from.
    assert floor_tuple_of(entry) == floor_tuple(base, closed=False)
    # Basis, closed and waiver_reason each move the tuple on their own,
    # with verdict and counts identical.
    assert floor_tuple(base, closed=True) != floor_tuple(base, closed=False)
    merged_basis = FloorResult(crew_ready=2, merged=0, waiting_on_owner=2, target=2,
                               basis="merged", verdict="below_floor")  # fmt: skip
    assert floor_tuple(merged_basis, closed=False) != floor_tuple(base, closed=False)
    waived = FloorResult(crew_ready=2, merged=0, waiting_on_owner=2, target=2,
                         basis="crew_ready", verdict="waived", waiver_reason="owner away")  # fmt: skip
    assert floor_tuple(waived, closed=False) != floor_tuple(base, closed=False)


def _floor_sweep(
    records: list[ActivityEntry],
    saved: list[QuestionRecord],
    qs: list[QuestionRecord],
    d: Decision,
    tasks: list[Task],
    gh_prs: dict[int, tuple[bool, str]],
) -> list[Any]:
    window = SprintWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    return evaluate_floors(
        decisions=[d],
        tasks_for=lambda _d: tasks,
        github_for=lambda _d: GH(gh_prs),
        questions=qs,
        save_question=saved.append,
        run_for=lambda _t: None,
        verdict_for=lambda _d, _n, _h: verdict(),
        crew_merging_for=lambda _d: False,
        is_closed=lambda _d, _t: False,
        window_for=lambda _d: window,
        floor_history=history_for(records),
        record=records.append,
        now=NOW,
    )


def test_sweep_changed_counts_same_verdict_writes_a_fresh_record() -> None:
    # Red-team hole 2: the verdict stays met while the counts move —
    # the owner merges one of the 2 ready PRs, and HQ must not keep
    # showing the stale "2 waiting on you": the second sweep writes a
    # new record because its state differs from the latest record.
    d = decision(1)  # target 1
    t1, t2 = task(d, 7), task(d, 8)
    records: list[ActivityEntry] = []
    saved: list[QuestionRecord] = []
    qs: list[QuestionRecord] = [merge_ask_q(7), merge_ask_q(8)]
    _floor_sweep(records, saved, qs, d, [t1, t2], {7: (False, "abc123"), 8: (False, "abc123")})
    assert len(records) == 1
    assert records[0].extra is not None and records[0].extra["waiting_on_owner"] == 2
    assert records[0].extra["verdict"] == "met"
    _floor_sweep(records, saved, qs, d, [t1, t2], {7: (True, "abc123"), 8: (False, "abc123")})
    assert len(records) == 2
    assert records[1].run_id != records[0].run_id
    assert records[1].extra is not None and records[1].extra["merged"] == 1
    assert records[1].extra["waiting_on_owner"] == 1
    assert records[1].extra["verdict"] == "met"


def test_sweep_met_below_met_writes_a_fresh_met_record() -> None:
    # Red-team hole 2: met -> below_floor -> met must not be lost to the
    # first met record's id; the return to met (with the merged count
    # moved meanwhile) writes a fresh met record.
    d = decision(1)  # target 1
    t = task(d, 7)
    records: list[ActivityEntry] = []
    saved: list[QuestionRecord] = []
    qs: list[QuestionRecord] = [merge_ask_q(7)]
    _floor_sweep(records, saved, qs, d, [t], {7: (False, "abc123")})
    assert records[-1].extra is not None and records[-1].extra["verdict"] == "met"
    first_met_id = records[-1].run_id
    # The merge ask is withdrawn: the PR is no longer ready -> below.
    qs[:] = [merge_ask_q(7, status=QuestionStatus.WITHDRAWN)]
    _floor_sweep(records, saved, qs, d, [t], {7: (False, "abc123")})
    assert records[-1].extra is not None and records[-1].extra["verdict"] == "below_floor"
    # The owner merges the PR: back to met, merged count now 1.
    _floor_sweep(records, saved, qs, d, [t], {7: (True, "abc123")})
    assert records[-1].extra is not None and records[-1].extra["verdict"] == "met"
    assert records[-1].run_id != first_met_id
    assert len(records) == 3


def _state_sweep(
    records: list[ActivityEntry],
    saved: list[QuestionRecord],
    qs: list[QuestionRecord],
    d: Decision,
    tasks: list[Task],
    gh_prs: dict[int, tuple[bool, str]],
    *,
    crew_merging: bool,
    closed: bool = False,
) -> list[Any]:
    window = SprintWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    return evaluate_floors(
        decisions=[d],
        tasks_for=lambda _d: tasks,
        github_for=lambda _d: GH(gh_prs),
        questions=qs,
        save_question=saved.append,
        run_for=lambda _t: None,
        verdict_for=lambda _d, _n, _h: verdict(),
        crew_merging_for=lambda _d: crew_merging,
        is_closed=lambda _d, _t: closed,
        window_for=lambda _d: window,
        floor_history=history_for(records),
        record=records.append,
        now=NOW,
    )


def test_sweep_consent_toggle_flip_back_writes_a_third_record() -> None:
    # Red-team hole 2 (rework): verdict + counts + target identical, only
    # the basis moves — met on crew_ready, below_floor when the consent
    # toggle flips the basis to merged, met again when it flips back.
    # The counts-in-the-id scheme wrote nothing the third time and HQ
    # kept showing the stale below_floor record; dedupe against the
    # LATEST record writes all three.
    d = decision(1)  # target 1
    t = task(d, 7)
    records: list[ActivityEntry] = []
    saved: list[QuestionRecord] = []
    qs: list[QuestionRecord] = [merge_ask_q(7)]
    gh = {7: (False, "abc123")}
    _state_sweep(records, saved, qs, d, [t], gh, crew_merging=False)
    _state_sweep(records, saved, qs, d, [t], gh, crew_merging=True)
    _state_sweep(records, saved, qs, d, [t], gh, crew_merging=False)
    assert len(records) == 3
    assert [e.run_id for e in records] == [f"sprint-floor-{d.id}-{n}" for n in range(3)]
    seen = [
        (e.extra["verdict"], e.extra["basis"], e.extra["crew_ready"], e.extra["merged"])
        for e in records
        if e.extra is not None
    ]
    assert seen == [
        ("met", "crew_ready", 1, 0),
        ("below_floor", "merged", 1, 0),
        ("met", "crew_ready", 1, 0),
    ]
    # The latest record is the second met — that is what HQ reads.
    assert records[-1].extra is not None and records[-1].extra["verdict"] == "met"


def test_sweep_close_with_identical_counts_writes_the_closed_record() -> None:
    # Red-team hole 2 (rework): ``closed`` was not in the old id, so an
    # in-window record followed by a close with identical counts never
    # wrote the closed=true record the crew-lead lead record needs.
    d = decision(1)  # target 1
    t = task(d, 7)
    records: list[ActivityEntry] = []
    saved: list[QuestionRecord] = []
    qs: list[QuestionRecord] = [merge_ask_q(7)]
    gh = {7: (False, "abc123")}
    _state_sweep(records, saved, qs, d, [t], gh, crew_merging=False, closed=False)
    assert len(records) == 1
    assert records[0].extra is not None and records[0].extra["closed"] is False
    _state_sweep(records, saved, qs, d, [t], gh, crew_merging=False, closed=True)
    assert len(records) == 2
    assert records[1].run_id == f"sprint-floor-{d.id}-1"
    assert records[1].extra is not None and records[1].extra["closed"] is True
    assert records[1].extra["verdict"] == records[0].extra["verdict"]  # type: ignore[index]
    # A further sweep at the same closed state writes nothing.
    _state_sweep(records, saved, qs, d, [t], gh, crew_merging=False, closed=True)
    assert len(records) == 2


def test_sweep_basis_change_alone_writes_a_fresh_record() -> None:
    # Red-team hole 2 (rework): verdict AND counts identical, only the
    # basis label changes — the latest record must not keep the stale
    # basis. One merged PR: crew_ready == merged == 1, so both bases met.
    d = decision(1)  # target 1
    t = task(d, 7)
    records: list[ActivityEntry] = []
    saved: list[QuestionRecord] = []
    qs: list[QuestionRecord] = [merge_ask_q(7)]
    gh = {7: (True, "abc123")}
    _state_sweep(records, saved, qs, d, [t], gh, crew_merging=False)
    _state_sweep(records, saved, qs, d, [t], gh, crew_merging=True)
    assert len(records) == 2
    assert records[0].extra is not None and records[0].extra["basis"] == "crew_ready"
    assert records[1].extra is not None and records[1].extra["basis"] == "merged"
    assert records[1].extra["verdict"] == "met"
    assert (records[1].extra["crew_ready"], records[1].extra["merged"]) == (1, 1)


def test_sweep_never_raises_on_a_broken_sprint() -> None:
    d = decision(1)

    def boom(_d: Decision) -> Any:
        raise RuntimeError("store down")

    out = evaluate_floors(
        decisions=[d],
        tasks_for=boom,
        github_for=lambda _d: None,
        questions=[],
        save_question=lambda q: None,
        run_for=lambda _t: None,
        verdict_for=lambda _d, _n, _h: None,
        crew_merging_for=lambda _d: None,
        is_closed=lambda _d, _t: False,
        window_for=None,
        floor_history=lambda _decision_id: [],
        record=lambda e: None,
        now=NOW,
    )
    assert out == []


def test_a_one_sprint_visit_counts_the_first_sprint_across_the_project() -> None:
    # The close pass visits one sprint through a one-decision store. Its
    # floor must still know an earlier sprint exists: target 2, not 1.
    first, later = decision(1), decision(4)
    t = task(later, 7)
    window = SprintWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=1))

    def sweep(**kw: Any) -> list[Any]:
        return evaluate_floors(
            decisions=[later],
            tasks_for=lambda _d: [t],
            github_for=lambda _d: GH({7: (True, "abc123")}),
            questions=[],
            save_question=lambda _q: None,
            run_for=lambda _t: None,
            verdict_for=lambda _d, _n, _h: verdict(),
            crew_merging_for=lambda _d: True,
            is_closed=lambda _d, _t: False,
            window_for=lambda _d: window,
            record=lambda _e: None,
            now=NOW,
            **kw,
        )

    assert sweep()[0].target == 1  # one sprint in view: it reads as the first
    assert sweep(first_sprint_from=[first, later])[0].target == 2
    assert sweep(first_sprint_from=[later])[0].target == 1


def test_the_one_decision_store_exposes_the_whole_history() -> None:
    from minions.scheduled.sprint_close import OneDecisionStore

    first, later = decision(1), decision(4)
    store = OneDecisionStore(SimpleNamespace(list_all=lambda: [first, later]), later)
    assert store.list_all() == [later]
    assert store.all_decisions() == [first, later]
