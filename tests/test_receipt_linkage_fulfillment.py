"""PR-D3: receipt linkage, fulfillment sync, midpoint routing, grace bound.

(a) A terminal close receipt counts complete only when its lead stage
    receipt links the records the lead stage wrote (the lead activity
    id + learning ids), or names a legitimate no-op.
(b) A late merge after terminal close appends a fulfillment on the
    ORIGINAL decision; the predecessor value check reads it and credits
    the original sprint; the terminal receipt stays byte-identical and
    the falsified learning fact is corrected by supersession.
(c) A healthy in-window midpoint visit runs floor/steer/lead without
    the terminal-only audit failure.
(d) The grace retry is bounded: after the bound the sprint lands on
    explicit unverified (scoped machinery recovery) and is not
    re-offered on day 1/10/100, while fresh work proceeds.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from minions.activity import ActivityEntry
from minions.jobs.models import sprint_close_key
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord
from minions.models.task import Task
from minions.scheduled.scheduler import (
    close_dues,
    closed_close_sprints,
    finished_close_keys,
    fulfillment_sync_keys,
)
from minions.sprint_audit import close_pass as cp
from minions.sprint_audit.floor import FloorResult
from minions.sprint_audit.value_check import evidence_from_records
from minions.sprints.window import SprintWindow

T = "11111111-1111-1111-1111-111111111111"
START = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
WINDOW = SprintWindow(START, START + timedelta(hours=1))


def decision(n: int, *, project: str = "go-tally") -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project=project, title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=DecisionStatus.EXECUTED, sprint_number=n,
        tenant_id=T, proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=START, resolved_at=START,
    )  # fmt: skip


def task(d: Decision, pr: int | None, *, status: str = "done", title: str = "FormatMoney") -> Task:
    return Task(
        decision_id=d.id, project=d.project, category="feature", title=title,
        description="d", owner_role="engineer", status=status, pr_number=pr, payload={},
    )  # fmt: skip


def deps_for(**overrides: Any) -> cp.CloseDeps:
    base: dict[str, Any] = {
        "receipts": cp.InMemoryReceiptStore(),
        "claims": cp.InMemoryClaimStore(),
        "terminal": cp.InMemoryTerminalStore(),
    }
    base.update(overrides)
    return cp.CloseDeps(**base)


def stages_with(lead: Any, calls: dict[str, int] | None = None) -> dict[str, Any]:
    stages: dict[str, Any] = {}
    for name in cp.STAGES:

        def make(name: str = name) -> Any:
            def fn(_ctx: cp.CloseContext) -> cp.StageResult:
                if calls is not None:
                    calls[name] = calls.get(name, 0) + 1
                return cp.StageResult(outcome="evaluated", written_ids=(f"{name}-rec",))

            return fn

        stages[name] = make()
    stages["lead"] = lead
    return stages


def floor_receipt_for(ctx: cp.CloseContext) -> cp.TerminalReceipt:
    floor = FloorResult(
        crew_ready=1, merged=0, waiting_on_owner=1, target=2, basis="crew_ready",
        verdict="below_floor", ready_prs=(7,), merged_prs=(),
    )  # fmt: skip
    return cp.build_terminal_receipt(
        decision=ctx.decision, window=ctx.window, floor=floor, tasks=[], prs=[], now=ctx.now
    )


def visit(deps: cp.CloseDeps, ds: list[Decision], which: str, now: datetime) -> cp.VisitReport:
    return cp.run_close_visit(
        deps=deps, decisions=ds, visit=which, now=now, window_for=lambda _d: WINDOW
    )


def lead_receipt(deps: cp.CloseDeps, d: Decision) -> cp.StageReceipt | None:
    return deps.receipts.latest(
        tenant_id=T, project=d.project, decision_id=str(d.id),
        window_start=WINDOW.start, phase="terminal", stage="lead",
    )  # fmt: skip


# ---- (a) written_ids linkage ----------------------------------------------------


def test_close_whose_lead_wrote_records_links_them_in_the_receipt() -> None:
    lead_id = cp.lead_snapshot_id("placeholder", 0)
    d = decision(1)
    lead_id = cp.lead_snapshot_id(d.id, 0)

    def lead(_ctx: cp.CloseContext) -> cp.StageResult:
        return cp.StageResult(outcome="evaluated", written_ids=(lead_id, "learning-42"))

    deps = deps_for(stages=stages_with(lead), terminal_receipt_for=floor_receipt_for)
    report = visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    receipt = lead_receipt(deps, d)
    assert receipt is not None
    assert receipt.written_ids == [lead_id, "learning-42"]
    assert cp.lead_receipt_satisfies(receipt)
    assert report.terminal_written  # the floor stage wrote the terminal receipt
    # And the sprint is closed for good: no second visit.
    assert visit(deps, [d], "grace", WINDOW.end + timedelta(hours=2)).visited == []


def test_lead_that_wrote_nothing_does_not_count_complete() -> None:
    calls: dict[str, int] = {}

    def lead(_ctx: cp.CloseContext) -> cp.StageResult:
        calls["lead"] = calls.get("lead", 0) + 1
        return cp.StageResult(outcome="evaluated")  # callback success, zero records

    deps = deps_for(stages=stages_with(lead, calls), terminal_receipt_for=floor_receipt_for)
    d = decision(1)
    visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    receipt = lead_receipt(deps, d)
    assert receipt is not None and receipt.outcome == "evaluated" and receipt.written_ids == []
    assert not cp.lead_receipt_satisfies(receipt)
    # The scheduler's closed-set reader agrees: this sprint is NOT closed.
    term = deps.terminal.terminal_for(tenant_id=T, project=d.project, decision_id=str(d.id))
    assert term is not None
    rows = [(T, d.project, str(d.id), "floor")]
    info = {(T, d.project, str(d.id)): ("evaluated", [], "")}
    assert closed_close_sprints(rows, info) == set()
    # The next visit re-runs the lead stage instead of dropping the sprint.
    visit(deps, [d], "grace", WINDOW.end + timedelta(minutes=40))
    assert calls["lead"] == 2


def test_lead_legitimate_noop_counts_complete() -> None:
    d = decision(1)

    def lead(_ctx: cp.CloseContext) -> cp.StageResult:
        return cp.StageResult(
            outcome="evaluated",
            reason="no-op: no-tasks — sprint has no tasks, so no lead snapshot is written",
        )

    deps = deps_for(stages=stages_with(lead), terminal_receipt_for=floor_receipt_for)
    visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    assert cp.lead_receipt_satisfies(lead_receipt(deps, d))
    assert visit(deps, [d], "grace", WINDOW.end + timedelta(hours=2)).visited == []


def test_closed_close_sprints_requires_the_matched_lead_snapshot_id() -> None:
    d = decision(1)
    rows = [(T, d.project, str(d.id), "floor")]
    key = (T, d.project, str(d.id))
    # written_ids naming ANOTHER sprint's lead snapshot: not a match.
    other = cp.lead_snapshot_id("someone-else", 0)
    assert closed_close_sprints(rows, {key: ("evaluated", [other], "")}) == set()
    # The matched lead snapshot id for THIS decision: closed.
    mine = cp.lead_snapshot_id(d.id, 0)
    assert closed_close_sprints(rows, {key: ("evaluated", [mine, "learning-1"], "")}) == {key}
    # A named legitimate no-op also closes.
    assert closed_close_sprints(
        rows, {key: ("evaluated", [], "no-op: no-tasks — nothing to lead")}
    ) == {key}


# ---- (b) fulfillment sync ---------------------------------------------------------


def _closed_sprint_with_late_merge() -> tuple[cp.CloseDeps, Decision, cp.TerminalReceipt]:
    d = decision(1)
    deps = deps_for(
        stages=stages_with(
            lambda _c: cp.StageResult(
                outcome="evaluated", written_ids=(cp.lead_snapshot_id(d.id, 0),)
            )
        )
    )
    receipt = cp.build_terminal_receipt(
        decision=d,
        window=WINDOW,
        floor=FloorResult(
            crew_ready=1,
            merged=0,
            waiting_on_owner=1,
            target=1,
            basis="merged",
            verdict="below_floor",
            ready_prs=(7,),
            merged_prs=(),
        ),
        tasks=[task(d, 7, status="review")],
        prs=[],
    )
    deps.terminal.put_terminal(receipt)
    # Seed the terminal lead receipt so the sprint counts closed.
    deps.receipts.put(
        cp.StageReceipt(
            tenant_id=T,
            project=d.project,
            decision_id=str(d.id),
            window_start=WINDOW.start,
            window_end=WINDOW.end,
            phase="terminal",
            stage="lead",
            outcome="evaluated",
            written_ids=[cp.lead_snapshot_id(d.id, 0)],
        )
    )
    deps.late_merges_for = lambda _d, _r: [  # type: ignore[method-assign]
        cp.Fulfillment(
            tenant_id=T,
            project=d.project,
            decision_id=str(d.id),
            pr_number=7,
            head_at_merge="head-abc",
            merge_sha="merge-def",
            merged_at=WINDOW.end + timedelta(hours=2),
            terminal_receipt_id=receipt.id,
        )
    ]
    return deps, d, receipt


def test_late_merge_syncs_to_original_decision_and_value_check_credits_it() -> None:
    deps, d, receipt = _closed_sprint_with_late_merge()
    before = receipt.model_dump_json()
    corrections: list[str] = []
    deps.learning_correction_for = lambda _d, rec: (
        corrections.append(  # type: ignore[method-assign]
            f"corrected-{rec.pr_number}"
        )
        or [f"learning-new-{rec.pr_number}"]
    )
    # A later visit for the already-closed sprint: the sync pass runs
    # even though the sprint is no longer a close candidate.
    report = visit(deps, [d], "grace", WINDOW.end + timedelta(days=1))
    assert report.visited == []  # the close chain did NOT re-run
    assert report.fulfillments_written == ["7:head-abc"]
    assert report.learning_corrections == ["learning-new-7"]
    got = deps.terminal.fulfillments_for(tenant_id=T, project=d.project, decision_id=str(d.id))
    assert len(got) == 1 and got[0].pr_number == 7
    # The floor receipt is unchanged, byte for byte.
    after = deps.terminal.terminal_for(tenant_id=T, project=d.project, decision_id=str(d.id))
    assert after is not None and after.model_dump_json() == before
    # Append-only: a second sync appends nothing.
    report2 = visit(deps, [d], "grace", WINDOW.end + timedelta(days=2))
    assert report2.fulfillments_written == []
    assert (
        len(deps.terminal.fulfillments_for(tenant_id=T, project=d.project, decision_id=str(d.id)))
        == 1
    )
    # The predecessor value check READs the fulfillment and records it
    # on the ORIGINAL decision as DELIVERED LATE (PR-D3b (iii)): the
    # at-close counts and verdict stand — a late merge does not erase
    # the original miss, so merged stays 0 and below_floor stays.
    floor_entry = ActivityEntry(
        timestamp=WINDOW.end, event="sprint_floor", run_id=f"sprint-floor-{d.id}-0",
        crew="sprint_audit", project=d.project, decision_id=str(d.id), agents=(),
        tenant_id=T,
        extra={
            "crew_ready": 1, "merged": 0, "waiting_on_owner": 1, "target": 1,
            "basis": "merged", "verdict": "below_floor", "closed": True,
            "ready_prs": [7], "merged_prs": [],
        },
    )  # fmt: skip
    evidence = evidence_from_records(decision=d, floor_entry=floor_entry, fulfillments=got)
    assert evidence is not None and evidence.floor is not None
    assert evidence.floor.merged == 0 and evidence.floor.merged_prs == ()
    assert evidence.floor.verdict == "below_floor"
    assert evidence.fulfilled_prs == (7,)
    assert evidence.delivered_late == (7,)
    assert evidence.close_assessment is not None and "PR #7" in evidence.close_assessment


def test_closed_sprint_gets_a_daily_fulfillment_sync_due_only() -> None:
    d = decision(1)
    row = (
        T,
        d.project,
        str(d.id),
        START,
        START,
        START.isoformat(),
        (START + timedelta(hours=1)).isoformat(),
    )
    grace = sprint_close_key(T, d.project, str(d.id), "grace")
    now = START + timedelta(days=2)
    # Grace finished 25h ago: a sync visit is due for the closed sprint.
    sync = fulfillment_sync_keys([(grace, now - timedelta(hours=25))], now)
    dues = close_dues(
        [row],
        closed_sprints={(T, d.project, str(d.id))},
        finished_keys={grace},
        cadence_by_project={},
        sync_keys=sync,
    )
    assert [x.visit for x in dues[(T, d.project)]] == ["grace"]
    # Grace finished 2h ago: no sync due yet, and no chain visits either.
    sync2 = fulfillment_sync_keys([(grace, now - timedelta(hours=2))], now)
    dues2 = close_dues(
        [row],
        closed_sprints={(T, d.project, str(d.id))},
        finished_keys={grace},
        cadence_by_project={},
        sync_keys=sync2,
    )
    assert dues2 == {}


# ---- (c) midpoint routing ---------------------------------------------------------


def test_midpoint_visit_runs_floor_steer_lead_without_audit_failure() -> None:
    calls: dict[str, int] = {}

    def lead(_c: cp.CloseContext) -> cp.StageResult:
        calls["lead"] = calls.get("lead", 0) + 1
        return cp.StageResult(outcome="evaluated", written_ids=("lead-1",))

    stages = stages_with(lead, calls)

    def audit(_ctx: cp.CloseContext) -> cp.StageResult:
        # The production midpoint audit stage is a named no-op (the
        # audit is closed-only); simulate it here.
        return cp.StageResult(
            outcome="evaluated",
            reason="no-op: audit is terminal-only; midpoint runs floor/steer/lead in-window",
        )

    stages["audit"] = audit
    deps = deps_for(stages=stages)
    d = decision(1)
    mid = START + timedelta(minutes=35)  # inside the exact window [START, START+1h)
    report = visit(deps, [d], "midpoint", mid)
    assert report.visited == [str(d.id)]
    assert calls.get("floor") == 1 and calls.get("steer") == 1 and calls.get("lead") == 1
    assert all(r.outcome != "failed" for r in report.receipts_written)
    assert all(r.phase == "midpoint" for r in report.receipts_written)
    # Midpoint receipts never satisfy terminal keys.
    assert lead_receipt(deps, d) is None


def test_production_midpoint_audit_stage_is_a_named_noop(monkeypatch: Any) -> None:
    from minions.scheduled import sprint_close as sc

    def boom(**_kwargs: Any) -> list[Any]:
        raise AssertionError("audit_closed_sprints must not run at midpoint")

    monkeypatch.setattr("minions.sprint_audit.close.audit_closed_sprints", boom)
    monkeypatch.delenv("MINIONS_DATABASE_URL", raising=False)
    d = decision(1)

    class _Store:
        def list_all(self) -> list[Decision]:
            return [d]

        def get(self, _id: Any) -> Decision:
            return d

    deps = sc.build_close_deps(
        store=_Store(),
        task_store=object(),
        engineer_runs_store=object(),
        manifests_by_key={},
        open_github_client=lambda _m: None,
    )
    ctx = cp.CloseContext(
        decision=d,
        window=WINDOW,
        phase="midpoint",
        visit="midpoint",
        now=START + timedelta(minutes=35),
        claim=None,  # type: ignore[arg-type]
    )
    result = deps.stages["audit"](ctx)
    assert result.outcome == "evaluated"
    assert result.reason.startswith("no-op: audit-terminal-only")
    assert WINDOW.start.isoformat() in result.reason and WINDOW.end.isoformat() in result.reason


# ---- (d) bounded grace retry --------------------------------------------------------


def test_grace_retry_exhaustion_lands_explicit_unverified() -> None:
    saved: list[QuestionRecord] = []
    calls: dict[str, int] = {}
    deps = deps_for(
        stages=stages_with(
            lambda _c: cp.StageResult(outcome="evaluated", written_ids=("lead-1",)), calls
        ),
        save_question=saved.append,
        questions=saved,
        close_attempts_for=lambda _d: cp.MAX_CLOSE_ATTEMPTS,
    )
    d = decision(1)
    report = visit(deps, [d], "grace", WINDOW.end + timedelta(days=100))
    assert calls == {}  # the chain did not re-run against the past cutoff
    receipt = deps.terminal.terminal_for(tenant_id=T, project=d.project, decision_id=str(d.id))
    assert receipt is not None and receipt.kind == "unverified"
    assert receipt.releases_planning is False
    assert len(saved) == 1 and "release planning anyway" in saved[0].question
    assert report.terminal_written == [receipt.id]
    # And the scheduler now counts the sprint closed (no more dues).
    rows = [(T, d.project, str(d.id), "unverified")]
    assert closed_close_sprints(rows, {}) == {(T, d.project, str(d.id))}


def test_grace_retry_is_not_reoffered_after_the_bound_but_fresh_work_is() -> None:
    from minions.scheduled.scheduler import CLOSE_GRACE_MAX_FINISHES

    now = START + timedelta(days=100)
    grace = sprint_close_key(T, "go-tally", "d-old", "grace")
    old = now - timedelta(days=99)
    # At the bound: the grace key counts finished forever (day 1/10/100 alike).
    assert finished_close_keys([(grace, old, CLOSE_GRACE_MAX_FINISHES)], now) == {grace}
    # Below the bound and stale: re-offered (the #714 retry still works).
    assert finished_close_keys([(grace, old, 1)], now) == set()

    # A fresh sprint's visits are unaffected by the old sprint's bound.
    def row(did: str) -> tuple[Any, ...]:
        return (
            T,
            "go-tally",
            did,
            START,
            START,
            START.isoformat(),
            (START + timedelta(hours=1)).isoformat(),
        )

    dues = close_dues(
        [row("d-old"), row("d-new")],
        closed_sprints=set(),
        finished_keys=finished_close_keys([(grace, old, CLOSE_GRACE_MAX_FINISHES)], now),
        cadence_by_project={},
    )
    assert sorted(x.visit for x in dues[(T, "go-tally")] if x.decision_id == "d-old") == [
        "end",
        "midpoint",
    ]
    assert len([x for x in dues[(T, "go-tally")] if x.decision_id == "d-new"]) == 3
