"""The crew-lead record (crew-lead-loop task 1, design D1 + D18)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from minions.activity import ActivityEntry
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord, QuestionStatus
from minions.models.task import Task
from minions.sprint_audit.floor import FloorResult, floor_entry
from minions.sprint_audit.lead import (
    EVENT,
    LeadDecision,
    append_decision_entry,
    build_lead_snapshot,
    commitment_approver,
    evaluate_leads,
    floor_result_from_entry,
    lead_decision_for_replan,
    lead_entry,
    lead_tuple,
    lead_tuple_of,
    render_close_assessment,
)

T = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def decision(n: int, **kw: Any) -> Decision:
    fields: dict[str, Any] = {
        "type": DecisionType.FEATURE, "project": "demo", "title": f"Sprint {n}",
        "summary": "s", "rationale": "r", "risk": "low",
        "status": DecisionStatus.EXECUTED, "sprint_number": n, "tenant_id": T,
        "proposer_role": "manager", "proposer_agent_id": "manager@demo",
        "created_at": NOW + timedelta(days=n),
    }  # fmt: skip
    fields.update(kw)
    return Decision(**fields)


def task(d: Decision, pr: int | None, **payload: Any) -> Task:
    return Task(
        decision_id=d.id, project=d.project, category="feature", title="t",
        description="d", owner_role="engineer", status="review", pr_number=pr,
        pr_url=f"https://github.com/o/r/pull/{pr}" if pr else None,
        payload=dict(payload),
    )  # fmt: skip


def floor(**kw: Any) -> FloorResult:
    base: dict[str, Any] = {
        "crew_ready": 2, "merged": 1, "waiting_on_owner": 1, "target": 2,
        "basis": "crew_ready", "verdict": "met",
        "ready_prs": (7, 8), "merged_prs": (7,),
    }  # fmt: skip
    base.update(kw)
    return FloorResult(**base)


def question(d: Decision, **kw: Any) -> QuestionRecord:
    fields: dict[str, Any] = {
        "project": "demo", "asker_role": "crew", "asker_agent_id": "crew@demo",
        "target_role": "operator", "question": "q?", "kind": "merge_pr",
        "related_decision_id": d.id, "status": QuestionStatus.OPEN,
    }  # fmt: skip
    fields.update(kw)
    return QuestionRecord(**fields)


# ---- commitment -----------------------------------------------------------------


def test_commitment_approver_from_the_decisions_records() -> None:
    # No stamp, no machinery marker: the owner's own approval path.
    assert commitment_approver(decision(2)) == "owner"
    # The within-policy path stamps its reason at approval time.
    assert (
        commitment_approver(decision(2, resolved_reason="Within your settings: low risk"))
        == "within_policy"
    )
    # An explicit stamp wins; the owner's stamps normalize to "owner".
    d = decision(2)
    d.__pydantic_extra__ = {"approved_by": "operator"}
    assert commitment_approver(d) == "owner"
    d2 = decision(2)
    d2.__pydantic_extra__ = {"approved_by": "product_owner"}
    assert commitment_approver(d2) == "product_owner"
    # Not yet approved: no commitment approver.
    assert commitment_approver(decision(2, status=DecisionStatus.PENDING)) is None


# ---- the snapshot: derived only, status copied ------------------------------------


def test_snapshot_status_copies_the_floor_counts() -> None:
    d = decision(2)
    snap = build_lead_snapshot(decision=d, floor=floor(), closed=False, tasks=[], questions=[])
    assert snap.status == {
        "crew_ready": 2, "merged": 1, "waiting_on_owner": 1, "target": 2,
        "basis": "crew_ready", "verdict": "met", "closed": False,
    }  # fmt: skip
    assert snap.commitment == {"target": 2, "basis": "crew_ready", "approver": "owner"}
    assert snap.close_assessment is None  # not closed: no assessment yet


def test_floor_result_round_trips_from_the_floor_record() -> None:
    entry = floor_entry(
        floor(), tenant_id=T, project="demo", decision_id="d1", sprint_number=2,
        closed=False, sequence=0, now=NOW,
    )  # fmt: skip
    back = floor_result_from_entry(entry)
    assert back is not None
    assert (back.crew_ready, back.merged, back.target) == (2, 1, 2)
    assert back.merged_prs == (7,) and back.ready_prs == (7, 8)


def test_replan_and_ruling_land_on_the_decisions_list() -> None:
    d = decision(2)
    original = task(d, 7)
    replacement = task(d, None, replan_of=str(original.id))
    ruling_q = question(
        d, kind="architecture", status=QuestionStatus.DECIDED,
        decided_by="product_owner", related_pr_number=7,
    )  # fmt: skip
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False,
        tasks=[original, replacement], questions=[ruling_q],
    )  # fmt: skip
    kinds = {(x.kind, x.actor) for x in snap.decisions}
    assert ("replan", "product_owner") in kinds
    assert ("ruling", "product_owner") in kinds
    replan = next(x for x in snap.decisions if x.kind == "replan")
    assert replan.object == {
        "original_task_id": str(original.id),
        "replacement_task_id": str(replacement.id),
    }
    assert replan.source_records == (f"task:{original.id}", f"task:{replacement.id}")
    ruling = next(x for x in snap.decisions if x.kind == "ruling")
    assert ruling.object["question_id"] == str(ruling_q.id)
    assert ruling.source_records == (f"question:{ruling_q.id}",)


def test_owner_decided_question_is_not_a_po_decision() -> None:
    d = decision(2)
    q = question(d, status=QuestionStatus.DECIDED, decided_by="operator")
    snap = build_lead_snapshot(decision=d, floor=floor(), closed=False, tasks=[], questions=[q])
    assert snap.decisions == ()


def test_auto_approval_is_a_decision_with_the_approver_as_actor() -> None:
    d = decision(2, resolved_reason="Within your settings: low risk")
    snap = build_lead_snapshot(decision=d, floor=floor(), closed=False, tasks=[], questions=[])
    assert snap.commitment is not None and snap.commitment["approver"] == "within_policy"
    auto = [x for x in snap.decisions if x.kind == "plan_auto_approval"]
    assert len(auto) == 1 and auto[0].actor == "within_policy"


def test_owner_touches_count_question_records_per_merged_pr() -> None:
    d = decision(2)
    u = "https://github.com/o/r/pull/"
    asked = {"status": QuestionStatus.ASKED}
    qs = [
        question(d, related_pr_number=7, related_pr_url=u + "7", **asked),
        question(d, related_pr_number=7, related_pr_url=u + "7", kind="architecture", **asked),
        question(d, related_pr_number=8, related_pr_url=u + "8", **asked),  # not merged: no
        question(d, related_pr_number=7, related_pr_url=u + "7",
                 status=QuestionStatus.WITHDRAWN),  # withdrawn: no
        # #826 r2 (Dot): /pull/70 is not PR 7, and a bare number is no identity.
        question(d, related_pr_url=u + "70", **asked),
        question(d, related_pr_number=7, **asked),
        # Put to the owner but never sent: no owner effort.
        question(d, related_pr_number=7, related_pr_url=u + "7"),
    ]  # fmt: skip
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7), task(d, 8)], questions=qs
    )
    assert snap.owner_touches["per_pr"] == {"7": 2}
    assert snap.owner_touches["total"] == 2
    assert snap.owner_touches["per_merged_pr"] == 2.0
    assert snap.owner_touches["counted"] == "question_records"


# ---- the close assessment template ---------------------------------------------------


def test_close_assessment_below_floor_names_the_po_and_the_verdict() -> None:
    text = render_close_assessment(
        sprint_number=2,
        floor=floor(verdict="below_floor", crew_ready=1, merged=0, waiting_on_owner=1),
        kpi_deltas=[{"kpi": "ci_pass_rate", "start": 0.5, "latest": 0.75}],
    )
    assert "closed below its delivery floor" in text
    assert "1 crew-ready of a target of 2" in text
    assert "ci_pass_rate: 0.5 -> 0.75" in text
    assert "The product owner owns this below-floor result." in text
    # Deterministic: the same records render the same text.
    again = render_close_assessment(
        sprint_number=2,
        floor=floor(verdict="below_floor", crew_ready=1, merged=0, waiting_on_owner=1),
        kpi_deltas=[{"kpi": "ci_pass_rate", "start": 0.5, "latest": 0.75}],
    )
    assert again == text


def test_close_snapshot_carries_the_assessment_and_kpi_deltas() -> None:
    d = decision(2)
    deltas = [{"kpi": "ci_pass_rate", "start": 0.5, "latest": 0.75}]
    snap = build_lead_snapshot(
        decision=d, floor=floor(verdict="below_floor"), closed=True,
        tasks=[], questions=[], kpi_deltas=deltas,
    )  # fmt: skip
    assert snap.close_assessment is not None
    assert "below its delivery floor" in snap.close_assessment
    assert "product owner" in snap.close_assessment
    assert snap.kpi_deltas == tuple(deltas)
    # An in-window snapshot carries neither.
    open_snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[], questions=[], kpi_deltas=deltas
    )
    assert open_snap.close_assessment is None and open_snap.kpi_deltas == ()


# ---- record writing: one per sprint, idempotent ---------------------------------------


def _sweep(
    records: list[ActivityEntry],
    d: Decision,
    *,
    floor_result: FloorResult,
    tasks: list[Task] | None = None,
    questions: list[QuestionRecord] | None = None,
    closed: bool = False,
) -> Any:
    return evaluate_leads(
        decisions=[d],
        tasks_for=lambda _d: tasks or [],
        floor_for=lambda _d: floor_result,
        questions=questions or [],
        is_closed=lambda _d, _t: closed,
        lead_history=lambda decision_id: [e for e in records if e.decision_id == str(decision_id)],
        kpi_deltas_for=lambda _d: [{"kpi": "ci", "start": 1, "latest": 2}],
        record=records.append,
        now=NOW,
    )


def test_sweep_writes_one_record_per_sprint_and_is_idempotent() -> None:
    d = decision(2)
    records: list[ActivityEntry] = []
    out = _sweep(records, d, floor_result=floor())
    assert len(out) == 1 and len(records) == 1
    assert records[0].event == EVENT
    assert records[0].run_id == f"sprint-lead-{d.id}-0"
    extra = records[0].extra or {}
    assert extra["crew_ready"] == 2 and extra["merged"] == 1  # the floor record's counts
    assert extra["commitment"] == {"target": 2, "basis": "crew_ready", "approver": "owner"}
    # A second identical sweep writes nothing.
    _sweep(records, d, floor_result=floor())
    assert len(records) == 1
    # The floor counts move: a fresh snapshot with the next sequence id.
    _sweep(records, d, floor_result=floor(crew_ready=2, merged=2, waiting_on_owner=0))
    assert len(records) == 2 and records[1].run_id == f"sprint-lead-{d.id}-1"
    # Closing writes the close snapshot (closed + assessment move the tuple).
    _sweep(records, d, floor_result=floor(crew_ready=2, merged=2, waiting_on_owner=0), closed=True)
    assert len(records) == 3
    assert (records[2].extra or {})["close_assessment"] is not None
    # And a repeated close writes nothing more.
    _sweep(records, d, floor_result=floor(crew_ready=2, merged=2, waiting_on_owner=0), closed=True)
    assert len(records) == 3


def test_sweep_replan_lands_on_the_record() -> None:
    d = decision(2)
    original = task(d, 7)
    replacement = task(d, None, replan_of=str(original.id))
    records: list[ActivityEntry] = []
    _sweep(records, d, floor_result=floor(), tasks=[original, replacement])
    decisions = (records[0].extra or {})["decisions"]
    assert [x["kind"] for x in decisions] == ["replan"]


def test_sweep_without_a_floor_record_writes_nothing() -> None:
    d = decision(2)
    records: list[ActivityEntry] = []
    out = evaluate_leads(
        decisions=[d],
        tasks_for=lambda _d: [],
        floor_for=lambda _d: None,
        questions=[],
        is_closed=lambda _d, _t: False,
        lead_history=lambda _id: [],
        record=records.append,
        now=NOW,
    )
    assert out == [] and records == []


def test_lead_tuple_round_trips_through_the_entry() -> None:
    d = decision(2)
    snap = build_lead_snapshot(decision=d, floor=floor(), closed=False, tasks=[], questions=[])
    entry = lead_entry(
        snap, tenant_id=T, project="demo", decision_id=d.id, sprint_number=2,
        sequence=0, now=NOW,
    )  # fmt: skip
    assert lead_tuple_of(entry) == lead_tuple(snap)


# ---- decisions emitted by the deciding paths (D18) -------------------------------------


def test_append_decision_entry_dedupes_and_sequences() -> None:
    d = decision(2)
    records: list[ActivityEntry] = []
    event = lead_decision_for_replan(
        original_task_id="t1", replacement_task_id="t2", project="demo"
    )
    first = append_decision_entry(
        record=records.append, history=records, tenant_id=T, project="demo",
        decision_id=d.id, sprint_number=2, decision_event=event, now=NOW,
    )  # fmt: skip
    assert first is not None and first.run_id == f"sprint-lead-{d.id}-decision-0"
    # The same decision emitted twice lands once.
    again = append_decision_entry(
        record=records.append, history=records, tenant_id=T, project="demo",
        decision_id=d.id, sprint_number=2, decision_event=event, now=NOW,
    )  # fmt: skip
    assert again is None and len(records) == 1
    # And the next snapshot absorbs it without duplicating the derived one.
    original = task(d, 7)
    original_id = str(original.id)
    replacement = task(d, None, replan_of=original_id)
    emitted = lead_decision_for_replan(
        original_task_id=original_id, replacement_task_id=str(replacement.id), project="demo"
    )
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[original, replacement],
        questions=[], extra_decisions=[emitted],
    )  # fmt: skip
    assert [x.kind for x in snap.decisions] == ["replan"]


def test_replan_path_emits_its_decision(tmp_path: Any) -> None:
    # Through crews/replan.py's deciding path: a successful replan calls
    # the recorder with the structured decision.
    from tests.test_replan_blocked import World, _blocked

    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision))
    recorded: list[LeadDecision] = []
    outcome = w.attempt(original, record_decision=recorded.append)
    assert outcome.status == "replanned"
    assert len(recorded) == 1
    assert recorded[0].kind == "replan" and recorded[0].actor == "product_owner"
    assert recorded[0].object["original_task_id"] == str(original.id)
    assert recorded[0].object["replacement_task_id"] == outcome.replacement_id


def test_judgment_path_emits_its_ruling() -> None:
    # Through questions/judgment.py's ruling path: a decided meeting
    # records the ruling as a structured lead decision.
    from datetime import timedelta

    from minions.questions.judgment import MeetingResult, Proposal, apply_result

    d = decision(2)
    q = question(d, kind="architecture")
    recorded: list[LeadDecision] = []
    result = MeetingResult(
        outcome="decided", reason="ok", risk="low", risk_reason="",
        proposal=Proposal(decision="ship the smaller step"),
    )  # fmt: skip
    apply_result(
        q, result, now=NOW, run_id="judgment-x", owner_deadline=timedelta(hours=96),
        record_decision=recorded.append,
    )  # fmt: skip
    assert q.status is QuestionStatus.DECIDED
    assert len(recorded) == 1
    assert recorded[0].kind == "ruling"
    assert recorded[0].object["question_id"] == str(q.id)
    assert recorded[0].source_records == (f"question:{q.id}",)


# ---- PR-E (b): ruling entries carry action, PR, head and apply outcome -----------


def _run(d: Decision, pr: int, **kw: Any) -> Any:
    from minions.crews.engineer_runs_store import EngineerRunRecord

    fields: dict[str, Any] = {
        "decision_id": str(d.id), "project": "demo", "tenant_id": T, "completed_at": NOW,
        "pr_number": pr, "pr_url": f"https://github.com/o/r/pull/{pr}", "pr_state": "open",
        "escalated_at_head": "abc123",
    }  # fmt: skip
    fields.update(kw)
    return EngineerRunRecord(**fields)


def _pr_ruling(d: Decision, **kw: Any) -> QuestionRecord:
    return question(
        d, status=QuestionStatus.DECIDED, decided_by="product_owner",
        decision="Close it.", pr_action="close", related_pr_number=7,
        related_pr_repo="o/r", related_pr_url="https://github.com/o/r/pull/7", **kw,
    )  # fmt: skip


def test_a_pr_ruling_entry_carries_action_pr_head_and_applied_outcome() -> None:
    d = decision(2)
    q = _pr_ruling(d)
    run = _run(d, 7, ruling_applied_question_id=str(q.id), ruling_applied_action="close")
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7)], questions=[q], runs=[run]
    )
    ruling = next(x for x in snap.decisions if x.kind == "ruling")
    assert ruling.object["action"] == "close"
    assert (ruling.object["pr_repo"], ruling.object["pr_number"]) == ("o/r", 7)
    assert ruling.object["head"] == "abc123"
    assert ruling.object["outcome"] == "applied"


def test_a_ruling_not_yet_applied_reads_waiting() -> None:
    d = decision(2)
    q = _pr_ruling(d)
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7)], questions=[q],
        runs=[_run(d, 7)],
    )  # fmt: skip
    ruling = next(x for x in snap.decisions if x.kind == "ruling")
    assert ruling.object["outcome"] == "waiting"


def test_the_derived_ruling_replaces_the_one_emitted_at_ruling_time() -> None:
    from minions.sprint_audit.lead import lead_decision_for_ruling

    d = decision(2)
    q = _pr_ruling(d)
    emitted = lead_decision_for_ruling(question=q)  # no run yet
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7)], questions=[q],
        extra_decisions=[emitted], runs=[_run(d, 7)],
    )  # fmt: skip
    rulings = [x for x in snap.decisions if x.kind == "ruling"]
    assert len(rulings) == 1 and rulings[0].object["outcome"] == "waiting"


def test_a_ruling_bound_through_the_sprints_pr_lands_on_the_lead() -> None:
    d = decision(2)
    q = _pr_ruling(d, related_decision_id=None)  # bound only by the task's PR
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7)], questions=[q]
    )
    assert any(x.kind == "ruling" for x in snap.decisions)


def test_a_ruling_on_a_direction_question_is_not_a_sprint_decision() -> None:
    from minions.sprint_audit.lead import lead_decision_for_ruling

    d = decision(2)
    q = question(
        d, kind=None, status=QuestionStatus.DECIDED, decided_by="product_owner",
        decision="Go with the narrower direction.", blocks="direction:abc",
    )  # fmt: skip
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[], questions=[q],
        extra_decisions=[lead_decision_for_ruling(question=q)],
    )  # fmt: skip
    assert not any(x.kind == "ruling" for x in snap.decisions)


# ---- #712: lead attribution binds on the exact identity chain only -------------


def test_cross_project_question_and_run_never_reach_a_sprints_lead_record() -> None:
    # Dot's fixture probe: sprint A (demo) has a task PR #7; project B
    # (other) has its own decided question about ITS PR #7 and an
    # engineer run that applied it. The production caller passes ALL
    # questions and runs — A's lead record must contain nothing from B.
    import json

    a = decision(2)
    b = decision(3, project="other")
    a_q = _pr_ruling(a)
    b_q = question(
        b, project="other", status=QuestionStatus.DECIDED, decided_by="product_owner",
        decision="Merge it.", pr_action="merge", related_pr_number=7,
        related_pr_repo="o/other", related_pr_url="https://github.com/o/other/pull/7",
    )  # fmt: skip
    b_run = _run(
        b, 7, project="other", pr_url="https://github.com/o/other/pull/7",
        escalated_at_head="badhead", ruling_applied_question_id=str(b_q.id),
        ruling_applied_action="merge",
    )  # fmt: skip
    records: list[ActivityEntry] = []
    out = evaluate_leads(
        decisions=[a],
        tasks_for=lambda _d: [task(a, 7)],
        floor_for=lambda _d: floor(),
        questions=[a_q, b_q],
        is_closed=lambda _d, _t: False,
        lead_history=lambda _id: [],
        record=records.append,
        now=NOW,
        runs=[b_run],
    )
    assert len(out) == 1
    snap = out[0]
    rulings = [x for x in snap.decisions if x.kind == "ruling"]
    assert len(rulings) == 1
    assert rulings[0].object["question_id"] == str(a_q.id)
    assert rulings[0].source_records == (f"question:{a_q.id}",)
    assert rulings[0].object["outcome"] != "applied"
    blob = json.dumps([x.to_dict() for x in snap.decisions])
    assert "o/other" not in blob  # no B repo
    assert "badhead" not in blob  # no B head / applied outcome
    assert str(b_q.id) not in blob  # no B question / source record
    assert f"engineer_run:{b.id}" not in blob
    # Owner touches are scoped to the sprint too: only A's question counts.
    assert snap.owner_touches["per_pr"] == {"7": 1}
    assert snap.owner_touches["total"] == 1


def test_a_run_whose_applied_action_disagrees_with_the_ruling_is_not_applied() -> None:
    # A stale same-repo run: its receipt stamps this question as applied
    # with action "merge", while the question decided "close".
    d = decision(2)
    q = _pr_ruling(d)
    run = _run(d, 7, ruling_applied_question_id=str(q.id), ruling_applied_action="merge")
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7)], questions=[q], runs=[run]
    )
    ruling = next(x for x in snap.decisions if x.kind == "ruling")
    assert ruling.object["outcome"] != "applied"
    assert ruling.object["outcome"] == "unverified"
    assert "applied_action" not in ruling.object


def test_an_orphan_emitted_ruling_is_not_promoted() -> None:
    from minions.sprint_audit.lead import lead_decision_for_ruling

    d = decision(2)
    orphan = _pr_ruling(d)  # a ruling whose question is not in scope at all
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7)], questions=[],
        extra_decisions=[lead_decision_for_ruling(question=orphan)],
    )  # fmt: skip
    assert not any(x.kind == "ruling" for x in snap.decisions)


def test_missing_evidence_reads_unverified_never_applied() -> None:
    d = decision(2)
    q = _pr_ruling(d)
    # No run at all: nothing evidences the ruling was carried out.
    snap = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7)], questions=[q]
    )
    ruling = next(x for x in snap.decisions if x.kind == "ruling")
    assert ruling.object["outcome"] == "unverified"
    # A receipt for this question with no recorded head (revision) is
    # likewise missing evidence, even when the action agrees.
    headless = _run(
        d, 7, escalated_at_head=None,
        ruling_applied_question_id=str(q.id), ruling_applied_action="close",
    )  # fmt: skip
    snap2 = build_lead_snapshot(
        decision=d, floor=floor(), closed=False, tasks=[task(d, 7)], questions=[q],
        runs=[headless],
    )  # fmt: skip
    ruling2 = next(x for x in snap2.decisions if x.kind == "ruling")
    assert ruling2.object["outcome"] == "unverified"
