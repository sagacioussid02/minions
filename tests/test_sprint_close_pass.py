"""The dedicated close pass (clean-sprint-unblock PR-D, design D-D).

Pins: frozen window, phase-keyed receipts, failed-stage grace re-run,
single-writer claim, failure receipts replacing silence, the immutable
terminal floor receipt + fulfillment channel, the audit give-up exit,
per-order reporting, machinery separation, dead-engineer independence,
coverage fairness, legacy backfill marks, and the scheduler's close
job materialization.
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from minions.jobs.fake import FakeJobStore
from minions.jobs.models import JobKind, sprint_close_key
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord
from minions.models.task import Task
from minions.scheduled.scheduler import (
    ProjectInput,
    SchedulerInputs,
    SprintCloseDue,
    materialize_jobs,
)
from minions.sprint_audit import close_pass as cp
from minions.sprint_audit.close import candidates
from minions.sprint_audit.floor import FloorResult, evaluate_floors
from minions.sprint_audit.rules import PrFile, SprintPR
from minions.sprints.window import SprintWindow

T = "11111111-1111-1111-1111-111111111111"
T2 = "22222222-2222-2222-2222-222222222222"
START = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
WINDOW = SprintWindow(START, START + timedelta(hours=1))


def decision(
    n: int,
    *,
    tenant: str = T,
    project: str = "demo",
    status: DecisionStatus = DecisionStatus.EXECUTED,
) -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project=project, title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=status, sprint_number=n, tenant_id=tenant,
        proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=START, resolved_at=START,
    )  # fmt: skip


def task(
    d: Decision,
    pr: int | None,
    *,
    status: str = "done",
    category: str = "feature",
    title: str = "Fix cents",
    payload: dict[str, Any] | None = None,
) -> Task:
    return Task(
        decision_id=d.id, project=d.project, category=category, title=title,
        description="d", owner_role="engineer", status=status, pr_number=pr,
        payload=payload or {},
    )  # fmt: skip


def deps_for(**overrides: Any) -> cp.CloseDeps:
    base: dict[str, Any] = {
        "receipts": cp.InMemoryReceiptStore(),
        "claims": cp.InMemoryClaimStore(),
        "terminal": cp.InMemoryTerminalStore(),
    }
    base.update(overrides)
    return cp.CloseDeps(**base)


def counting_stages(calls: dict[str, int], fail_at: str | None = None) -> dict[str, Any]:
    stages: dict[str, Any] = {}
    for name in cp.STAGES:

        def make(name: str = name) -> Any:
            def fn(_ctx: cp.CloseContext) -> cp.StageResult:
                calls[name] = calls.get(name, 0) + 1
                if fail_at == name:
                    raise RuntimeError(f"{name} broke")
                return cp.StageResult(outcome="evaluated", written_ids=(f"{name}-1",))

            return fn

        stages[name] = make()
    return stages


def visit(deps: cp.CloseDeps, ds: list[Decision], which: str, now: datetime) -> cp.VisitReport:
    return cp.run_close_visit(
        deps=deps, decisions=ds, visit=which, now=now, window_for=lambda _d: WINDOW
    )


# ---- D-D1: frozen window + due times ------------------------------------------


def test_frozen_window_unmoved_by_cadence_change() -> None:
    d = decision(1)
    first = cp.freeze_window(d, 1)
    again = cp.freeze_window(d, 168)  # cadence changed mid-sprint
    assert again == first
    assert cp.frozen_window(d) == first
    assert first.end - first.start == timedelta(hours=1)


def test_due_times_one_hour_sprint_midpoint_inside_second_half() -> None:
    dues = cp.due_times(WINDOW)
    assert WINDOW.start + timedelta(minutes=30) < dues["midpoint"] < WINDOW.end
    assert dues["end"] == WINDOW.end
    assert dues["grace"] == WINDOW.end + cp.GRACE


def test_close_job_kind_and_dedupe_key() -> None:
    assert JobKind.SPRINT_CLOSE.value == "sprint_close"
    key = sprint_close_key(T, "demo", "dec-1", "end")
    assert key == f"{T}:demo:sprint_close:dec-1:end"
    with pytest.raises(ValueError):
        sprint_close_key(T, "demo", "dec-1", "whenever")


def test_scheduler_materializes_close_jobs_from_frozen_window() -> None:
    store = FakeJobStore()
    tenant = UUID(T)
    dues = tuple(
        SprintCloseDue(
            tenant_id=tenant,
            project="demo",
            decision_id="dec-1",
            visit=v,
            run_at=WINDOW.end,
        )
        for v in ("midpoint", "end", "grace")
    )
    inputs = SchedulerInputs(
        projects=[ProjectInput(tenant_id=tenant, project="demo", created_at=START, close_due=dues)]
    )
    materialize_jobs(store, inputs, START)
    jobs = [j for j in store.all() if j.kind == JobKind.SPRINT_CLOSE]
    assert len(jobs) == 3
    assert {j.payload["visit"] for j in jobs} == {"midpoint", "end", "grace"}
    # Re-materializing while pending is a dedupe no-op.
    materialize_jobs(store, inputs, START)
    assert len([j for j in store.all() if j.kind == JobKind.SPRINT_CLOSE]) == 3


# ---- D-D3: phase-keyed receipts, idempotence, resume ---------------------------


def test_midpoint_receipts_do_not_satisfy_terminal_keys() -> None:
    calls: dict[str, int] = {}
    deps = deps_for(stages=counting_stages(calls))
    d = decision(1)
    mid = START + timedelta(minutes=40)
    visit(deps, [d], "midpoint", mid)
    assert all(
        deps.receipts.latest(
            tenant_id=T,
            project="demo",
            decision_id=str(d.id),
            window_start=WINDOW.start,
            phase="midpoint",
            stage=s,
        )
        is not None
        for s in cp.STAGES
    )
    end = visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    # Terminal stages ran DISTINCTLY despite the midpoint receipts.
    assert calls == dict.fromkeys(cp.STAGES, 2)
    assert all(
        deps.receipts.latest(
            tenant_id=T,
            project="demo",
            decision_id=str(d.id),
            window_start=WINDOW.start,
            phase="terminal",
            stage=s,
        )
        is not None
        for s in cp.STAGES
    )
    assert end.visited == [str(d.id)]
    # Repeat + grace visits duplicate nothing.
    calls.clear()
    visit(deps, [d], "grace", WINDOW.end + timedelta(minutes=31))
    assert calls == {}


def test_failed_stage_reruns_at_grace_and_resumes() -> None:
    calls: dict[str, int] = {}
    state = {"fail": True}

    def steer(_ctx: cp.CloseContext) -> cp.StageResult:
        calls["steer"] = calls.get("steer", 0) + 1
        if state["fail"]:
            raise RuntimeError("steering broke")
        return cp.StageResult(outcome="added")

    stages = counting_stages(calls)
    stages["steer"] = steer
    deps = deps_for(stages=stages)
    d = decision(1)
    visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    failed = deps.receipts.latest(
        tenant_id=T,
        project="demo",
        decision_id=str(d.id),
        window_start=WINDOW.start,
        phase="terminal",
        stage="steer",
    )
    assert failed is not None and failed.outcome == "failed"
    assert failed.failure is not None and failed.failure["step"] == "steer"
    assert failed.failure["kind"] == "machinery"
    # The chain stopped at steer: learning/lead never ran.
    assert "learning" not in calls and "lead" not in calls
    state["fail"] = False
    calls.clear()
    visit(deps, [d], "grace", WINDOW.end + timedelta(minutes=31))
    # Resumed at steer; audit/floor/replan were NOT re-run.
    assert calls == {"steer": 1, "learning": 1, "lead": 1}


def test_midpoint_visit_after_window_end_records_missed_and_adds_no_work() -> None:
    calls: dict[str, int] = {}
    deps = deps_for(stages=counting_stages(calls))
    d = decision(1)
    visit(deps, [d], "midpoint", WINDOW.end + timedelta(minutes=10))
    assert calls == {}  # no stage ran: no work was added
    missed = deps.receipts.latest(
        tenant_id=T,
        project="demo",
        decision_id=str(d.id),
        window_start=WINDOW.start,
        phase="midpoint",
        stage="floor",
    )
    assert missed is not None and missed.outcome == "missed"


def test_scheduler_down_across_midpoint_and_end_recovers_terminal_close() -> None:
    calls: dict[str, int] = {}
    deps = deps_for(stages=counting_stages(calls))
    d = decision(1)
    # Scheduler down across both due times; recovery visit is the END
    # visit, late — the terminal close still runs under the terminal key.
    visit(deps, [d], "end", WINDOW.end + timedelta(hours=5))
    assert all(
        deps.receipts.latest(
            tenant_id=T,
            project="demo",
            decision_id=str(d.id),
            window_start=WINDOW.start,
            phase="terminal",
            stage=s,
        )
        is not None
        for s in cp.STAGES
    )


# ---- D-D4: failure receipts, one tenant broken ---------------------------------


def test_broken_github_one_tenant_failed_receipt_others_close() -> None:
    def audit(ctx: cp.CloseContext) -> cp.StageResult:
        if ctx.decision.tenant_id == T:
            raise RuntimeError("GitHub 502")
        return cp.StageResult(outcome="evaluated")

    stages = counting_stages({})
    stages["audit"] = audit
    deps = deps_for(stages=stages)
    bad = decision(1, tenant=T, project="go-tally")
    good = decision(1, tenant=T2, project="ts-tally")
    report = cp.run_close_visit(
        deps=deps,
        decisions=[bad, good],
        visit="end",
        now=WINDOW.end + timedelta(minutes=1),
        window_for=lambda _d: WINDOW,
    )
    failed = deps.receipts.latest(
        tenant_id=T,
        project="go-tally",
        decision_id=str(bad.id),
        window_start=WINDOW.start,
        phase="terminal",
        stage="audit",
    )
    assert failed is not None and failed.outcome == "failed"
    assert failed.failure is not None and "GitHub" in failed.failure["summary"]
    assert str(good.id) in report.visited
    assert (
        deps.receipts.latest(
            tenant_id=T2,
            project="ts-tally",
            decision_id=str(good.id),
            window_start=WINDOW.start,
            phase="terminal",
            stage="lead",
        )
        is not None
    )


def test_claim_store_error_writes_failure_receipt_and_pass_proceeds() -> None:
    class ExplodingClaims(cp.InMemoryClaimStore):
        def acquire(self, **kw: Any) -> Any:
            if kw["project"] == "bad":
                raise RuntimeError("claim store down")
            return super().acquire(**kw)

    deps = deps_for(claims=ExplodingClaims(), stages=counting_stages({}))
    bad = decision(1, project="bad")
    good = decision(2, project="good")
    report = cp.run_close_visit(
        deps=deps,
        decisions=[bad, good],
        visit="end",
        now=WINDOW.end + timedelta(minutes=1),
        window_for=lambda _d: WINDOW,
    )
    assert str(bad.id) in report.skipped_claim
    assert any(
        r.outcome == "failed" and r.failure and r.failure["step"] == "claim_acquire"
        for r in report.receipts_written
    )
    assert str(good.id) in report.visited


# ---- A3: audit give-up exit -------------------------------------------------------


def _question_sink() -> tuple[list[QuestionRecord], Any]:
    saved: list[QuestionRecord] = []
    return saved, saved.append


def test_audit_give_up_writes_unverified_receipt_and_one_owner_question() -> None:
    saved, save = _question_sink()
    deps = deps_for(
        stages=counting_stages({}),
        audit_state_for=lambda _d: (False, 3),
        save_question=save,
        questions=saved,
    )
    d = decision(3)
    visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    receipt = deps.terminal.terminal_for(tenant_id=T, project="demo", decision_id=str(d.id))
    assert receipt is not None and receipt.kind == "unverified"
    assert receipt.releases_planning is False
    assert len(saved) == 1
    assert "release planning anyway" in saved[0].question
    # A second visit files no second question and writes no second kind.
    visit(deps, [d], "grace", WINDOW.end + timedelta(minutes=31))
    assert len(saved) == 1


def test_audit_retries_remaining_writes_failure_receipt_not_unverified() -> None:
    saved, save = _question_sink()

    def audit(_ctx: cp.CloseContext) -> cp.StageResult:
        raise RuntimeError("GitHub 502")

    stages = counting_stages({})
    stages["audit"] = audit
    deps = deps_for(
        stages=stages,
        audit_state_for=lambda _d: (False, 2),
        save_question=save,
        questions=saved,
    )
    d = decision(3)
    visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    assert deps.terminal.terminal_for(tenant_id=T, project="demo", decision_id=str(d.id)) is None
    assert saved == []
    failed = deps.receipts.latest(
        tenant_id=T,
        project="demo",
        decision_id=str(d.id),
        window_start=WINDOW.start,
        phase="terminal",
        stage="audit",
    )
    assert failed is not None and failed.outcome == "failed"


# ---- D-D4: immutable terminal receipt, late merges, as-of evidence --------------


def _floor(merged: int = 1, ready: int = 2) -> FloorResult:
    return FloorResult(
        crew_ready=ready,
        merged=merged,
        waiting_on_owner=ready - merged,
        target=2,
        basis="crew_ready",
        verdict="below_floor",
        ready_prs=(7,),
        merged_prs=(7,) if merged else (),
    )


def test_terminal_receipt_freezes_cutoff_and_separates_merge_sha_from_head() -> None:
    d = decision(1)
    t = task(d, 7)
    pr = SprintPR(7, True, (PrFile("src/a.py", 40, 2, "@@\n+x"),), str(t.id))
    facts = {
        7: {
            "reviewed_head": "head-abc",
            "merge_sha": "merge-def",
            "merged_at": WINDOW.end - timedelta(minutes=5),
            "merged_at_evidence": "verified",
            "evidence": "verified",
        }
    }
    receipt = cp.build_terminal_receipt(
        decision=d,
        window=WINDOW,
        floor=_floor(),
        tasks=[t],
        prs=[pr],
        pr_facts=facts,
    )
    assert receipt.prs[0]["reviewed_head"] == "head-abc"
    assert receipt.prs[0]["merge_sha"] == "merge-def"
    assert receipt.prs[0]["reviewed_head"] != receipt.prs[0]["merge_sha"]
    # A merge after the cutoff is NOT in the receipt.
    facts[7]["merged_at"] = WINDOW.end + timedelta(minutes=5)
    late = cp.build_terminal_receipt(
        decision=d,
        window=WINDOW,
        floor=_floor(),
        tasks=[t],
        prs=[pr],
        pr_facts=facts,
    )
    assert late.prs == []
    # Missing as-of evidence: the field is unverified, the PR uncounted.
    facts[7] = {"reviewed_head": "h", "merge_sha": None, "merged_at": None}
    unver = cp.build_terminal_receipt(
        decision=d,
        window=WINDOW,
        floor=_floor(),
        tasks=[t],
        prs=[pr],
        pr_facts=facts,
    )
    assert unver.prs == [] and unver.consent_asof == "unverified"


def test_late_merge_appends_fulfillment_terminal_receipt_byte_identical() -> None:
    deps = deps_for(stages=counting_stages({}))
    d = decision(1)
    receipt = cp.build_terminal_receipt(
        decision=d,
        window=WINDOW,
        floor=_floor(merged=0, ready=0),
        tasks=[],
        prs=[],
    )
    deps.terminal.put_terminal(receipt)
    before = receipt.model_dump_json()
    deps.late_merges_for = lambda _d, _r: [  # type: ignore[method-assign]
        cp.Fulfillment(
            tenant_id=T,
            project="demo",
            decision_id=str(d.id),
            pr_number=7,
            head_at_merge="head-abc",
            merge_sha="merge-def",
            merged_at=WINDOW.end + timedelta(hours=2),
            terminal_receipt_id=receipt.id,
        )
    ]
    # A grace visit against an already-terminal sprint: the sprint is no
    # longer a candidate, so drive the fulfillment channel directly —
    # the same call the terminal visit makes.
    ctx = cp.CloseContext(
        decision=d,
        window=WINDOW,
        phase="terminal",
        visit="grace",
        now=WINDOW.end + timedelta(hours=3),
        claim=None,  # type: ignore[arg-type]
    )
    report = cp.VisitReport()
    cp._late_merge_fulfillments(deps, ctx, report)
    cp._late_merge_fulfillments(deps, ctx, report)  # re-observation: no second record
    got = deps.terminal.fulfillments_for(tenant_id=T, project="demo", decision_id=str(d.id))
    assert len(got) == 1 and report.fulfillments_written == ["7:head-abc"]
    after = deps.terminal.terminal_for(tenant_id=T, project="demo", decision_id=str(d.id))
    assert after is not None and after.model_dump_json() == before
    assert after.verdict == "below_floor"  # never greened by the late merge


def test_floor_sweep_writes_no_record_after_terminal_receipt() -> None:
    d = decision(1)
    t = task(d, 7)
    records: list[Any] = []

    class GH:
        def get_pull_request(self, n: int) -> Any:
            return SimpleNamespace(merged=True, head_sha="abc")

        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
            return [{"filename": "src/a.py", "additions": 40, "deletions": 2, "patch": "@@\n+x"}]

    run = SimpleNamespace(
        work_order_check_results=[],
        work_order_failure_decision_id=None,
        work_order_checked_key=None,
    )
    evaluate_floors(
        decisions=[d],
        tasks_for=lambda _d: [t],
        github_for=lambda _d: GH(),
        questions=[],
        save_question=lambda q: None,
        run_for=lambda _t: run,
        verdict_for=lambda _d, _n, _h: None,
        crew_merging_for=lambda _d: False,
        is_closed=lambda _d, _t: True,
        window_for=lambda _d: WINDOW,
        floor_history=lambda _did: [],
        record=records.append,
        now=WINDOW.end,
        has_terminal_receipt=lambda _d: True,
    )
    assert [e for e in records if e.event == "sprint_floor"] == []


def test_close_report_shows_ready_and_merged_separately() -> None:
    d = decision(1)
    receipt = cp.build_terminal_receipt(
        decision=d,
        window=WINDOW,
        floor=_floor(merged=1, ready=2),
        tasks=[],
        prs=[],
    )
    lines = cp.close_report_lines(receipt)
    assert lines[0] == "2 ready · 1 merged"


# ---- D-D5 / D-D8: per-order report, owner touches, machinery ---------------------


def test_per_order_report_doc_only_pr_against_code_work_order() -> None:
    d = decision(1)
    t = task(d, 5, title="Fix cents rounding", category="feature")
    doc_pr = SprintPR(5, True, (PrFile("docs/notes.md", 30, 0, "@@\n+x"),), str(t.id))
    report = cp.per_order_report(decision=d, tasks=[t], prs=[doc_pr])
    assert report[0]["order_title"] == "Fix cents rounding"
    assert report[0]["order_category"] == "feature"
    assert report[0]["classes"] == ["docs"]
    assert report[0]["meaningful"] is False  # reads as doc-only, not as shipped


def test_machinery_blocked_orders_are_not_crew_failures() -> None:
    d = decision(1)
    machinery = task(
        d,
        None,
        status="blocked",
        payload={"blocked_reason_code": "guardrail_allowlist"},
    )
    crew = task(d, None, status="blocked", payload={"blocked_reason_code": "retry_cap_reached"})
    assert cp.is_machinery_block(machinery) is True
    assert cp.is_machinery_block(crew) is False
    blocked = cp.machinery_blocked_orders([machinery, crew])
    assert [b["task_id"] for b in blocked] == [str(machinery.id)]
    # The learning stage's task filter excludes machinery blocks.
    assert cp.learnable_tasks([machinery, crew]) == [crew]


def test_owner_touch_on_late_answer_counts_on_its_own_sprint() -> None:
    d = decision(1)
    t = task(d, 7)
    q = QuestionRecord(
        project="demo",
        asker_role="engineer",
        asker_agent_id="engineer@demo",
        target_role="operator",
        question="merge?",
        related_pr_number=7,
        status="answered",
        answered_by="operator",
        answer="yes",
    )
    # #826 r2 (Dot): a bare PR number never binds (another project's PR #7
    # would count here); the exact identity of this sprint's task does.
    assert cp.owner_touches_for_sprint(decision=d, tasks=[t], questions=[q])["total"] == 0
    url = "https://github.com/acme/demo/pull/7"
    t = t.model_copy(update={"pr_url": url})
    q = q.model_copy(update={"related_pr_repo": "acme/demo", "related_pr_url": url})
    touches = cp.owner_touches_for_sprint(decision=d, tasks=[t], questions=[q])
    assert touches["total"] == 1 and touches["answered"] == 1


# ---- A5: dead engineer run --------------------------------------------------------


def test_dead_engineer_run_does_not_starve_close() -> None:
    # The close deps carry NO engineer-run dependency at all (structural):
    import dataclasses

    assert not any("engineer" in f.name for f in dataclasses.fields(cp.CloseDeps))

    def dead_engineer_sweep() -> None:
        raise RuntimeError("execute job died on a blocked engineer run")

    with pytest.raises(RuntimeError):
        dead_engineer_sweep()
    calls: dict[str, int] = {}
    deps = deps_for(stages=counting_stages(calls))
    d = decision(1)
    visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    assert calls.get("floor") == 1 and calls.get("lead") == 1


# ---- D-D6: coverage -----------------------------------------------------------------


def test_coverage_all_sprints_oldest_first_bounded_per_visit() -> None:
    ds = [decision(n) for n in (3, 1, 2, 5, 4)]
    got = cp.eligible_candidates(ds, has_terminal=lambda _d: False, per_visit=2)
    assert [d.sprint_number for d in got] == [1, 2]
    done = {str(ds[1].id), str(ds[2].id)}
    got2 = cp.eligible_candidates(ds, has_terminal=lambda d: str(d.id) in done, per_visit=2)
    assert [d.sprint_number for d in got2] == [3, 4]
    # The audit candidates() coverage cap is gone: S1 of 3 is a candidate.
    assert {c.decision.sprint_number for c in candidates(ds[:3])} == {1, 2, 3}


# ---- D-D2 / A8: the claim -------------------------------------------------------------


def test_claim_concurrency_in_memory_one_holder_fencing() -> None:
    store = cp.InMemoryClaimStore()
    now = START
    results: list[Any] = []

    def race(holder: str) -> None:
        results.append(
            store.acquire(
                tenant_id=T,
                project="demo",
                decision_id="dec-1",
                window_start=WINDOW.start,
                holder=holder,
                now=now,
            )
        )

    threads = [threading.Thread(target=race, args=(f"h{i}",)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    winners = [c for c in results if c is not None]
    assert len(winners) == 1
    # TTL frees only an UNTOUCHED claim; fencing increments on takeover
    # and the old holder's commit check fails.
    old = winners[0]
    later = now + cp.CLAIM_TTL + timedelta(minutes=1)
    assert store.mark_touched(old) is True
    assert (
        store.acquire(
            tenant_id=T,
            project="demo",
            decision_id="dec-1",
            window_start=WINDOW.start,
            holder="other",
            now=later,
        )
        is None
    )  # touched: expiry alone never frees it
    assert store.release(old) is True
    # Takeover of an expired UNTOUCHED claim increments the fencing
    # token, and the old holder's commit check then fails.
    stale = store.acquire(
        tenant_id=T,
        project="demo",
        decision_id="dec-2",
        window_start=WINDOW.start,
        holder="first",
        now=now,
    )
    assert stale is not None
    fresh = store.acquire(
        tenant_id=T,
        project="demo",
        decision_id="dec-2",
        window_start=WINDOW.start,
        holder="other",
        now=later,
    )
    assert fresh is not None and fresh.fencing == stale.fencing + 1
    assert store.assert_holder(stale) is False
    assert store.assert_holder(fresh) is True


def test_execute_approved_close_sections_share_the_claim() -> None:
    # Structural single-writer pin: _audit_sprints acquires the close
    # claim and skips visibly when it is held.
    import inspect

    from minions.scheduled import execute_approved

    src = inspect.getsource(execute_approved._audit_sprints)
    assert "make_close_stores" in src
    assert "close claim held" in src
    assert "FilteredStore" in src


TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")


def _pg_race(holder: str) -> str | None:
    from minions.sprint_audit.close_pass import PostgresClaimStore

    store = PostgresClaimStore(TEST_DB)  # type: ignore[arg-type]
    claim = store.acquire(
        tenant_id=T,
        project="demo",
        decision_id="race-dec",
        window_start=WINDOW.start,
        holder=holder,
        now=START,
    )
    return claim.holder if claim else None


@pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
def test_claim_concurrency_real_db_two_processes() -> None:
    import multiprocessing
    from pathlib import Path

    import psycopg

    assert TEST_DB is not None
    migration = (
        Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0058_sprint_close.sql"
    )
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(migration.read_text())
        conn.execute("TRUNCATE sprint_close_claims")
    with multiprocessing.get_context("fork").Pool(2) as pool:
        winners = [w for w in pool.map(_pg_race, ["proc-a", "proc-b"]) if w]
    assert len(winners) == 1  # exactly one holder, no duplicate side effects


# ---- Item 10: legacy backfill ----------------------------------------------------------


def test_legacy_backfill_marks_unknown_and_files_one_question() -> None:
    saved, save = _question_sink()
    deps = deps_for(save_question=save, questions=saved)
    d = decision(0)  # go-tally Sprint 0's shape: closed before the machinery
    report = cp.backfill_legacy_sprints(
        deps=deps,
        decisions=[d],
        has_audit_row=lambda _d: True,
        window_for=lambda _d: WINDOW,
        now=WINDOW.end + timedelta(days=1),
    )
    receipt = deps.terminal.terminal_for(tenant_id=T, project="demo", decision_id=str(d.id))
    assert receipt is not None and receipt.kind == "legacy_backfill"
    assert receipt.evidence == {"floor": "UNKNOWN", "lead": "UNKNOWN", "consent": "UNKNOWN"}
    assert receipt.releases_planning is False
    assert report.visited == [str(d.id)] and len(saved) == 1
    # Second run: the sprint has its mark; nothing is duplicated.
    cp.backfill_legacy_sprints(
        deps=deps,
        decisions=[d],
        has_audit_row=lambda _d: True,
        window_for=lambda _d: WINDOW,
        now=WINDOW.end + timedelta(days=2),
    )
    assert len(saved) == 1


# ---- a stage that fails after the terminal receipt is resumed (Dec 27) --------


def _floor_receipt(ctx: cp.CloseContext) -> cp.TerminalReceipt:
    d = ctx.decision
    return cp.TerminalReceipt(
        id=f"term-{d.id}", tenant_id=d.tenant_id or "", project=d.project,
        decision_id=str(d.id), sprint_number=d.sprint_number, cutoff=ctx.window.end,
    )  # fmt: skip


def test_a_stage_failing_after_the_terminal_receipt_resumes_next_visit() -> None:
    calls: dict[str, int] = {}
    deps = deps_for(
        stages=counting_stages(calls, fail_at="steer"), terminal_receipt_for=_floor_receipt
    )
    d = decision(1)
    first = visit(deps, [d], "end", WINDOW.end + timedelta(minutes=1))
    assert first.terminal_written  # the floor stage wrote it
    assert "lead" not in calls  # the chain stopped at steer
    # The stage is fixed; the grace visit still sees this sprint and
    # resumes at steer, without rerunning audit or floor.
    deps.stages["steer"] = counting_stages(calls)["steer"]
    second = visit(deps, [d], "grace", WINDOW.end + timedelta(minutes=40))
    assert second.visited == [str(d.id)]
    assert calls["audit"] == 1 and calls["floor"] == 1
    assert calls["lead"] == 1
    # Once the lead stage is satisfied the sprint is closed for good.
    third = visit(deps, [d], "grace", WINDOW.end + timedelta(hours=2))
    assert third.visited == []


def test_closed_close_sprints_waits_for_the_lead_stage() -> None:
    from minions.scheduled.scheduler import closed_close_sprints

    rows = [(T, "demo", "d1", "floor"), (T, "demo", "d2", "floor"), (T, "demo", "d3", "unverified")]
    leads = {(T, "demo", "d1"): "evaluated", (T, "demo", "d2"): "failed"}
    assert closed_close_sprints(rows, leads) == {(T, "demo", "d1"), (T, "demo", "d3")}
