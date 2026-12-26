"""The value check: floor-result consumption (crew-lead-loop task 2, D2 + D16 Phase A)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.crews import planning
from minions.crews.planning import _sprint_context_block, run_planning_crew
from minions.goals.settle import SettledGoal
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.sprint_audit.floor import FloorResult, floor_entry
from minions.sprint_audit.lead import build_lead_snapshot, lead_entry
from minions.sprint_audit.value_check import (
    UNANSWERED_STAMP,
    CloseEvidence,
    close_evidence_block,
    close_evidence_for,
    floor_violations,
    has_floor_order,
    is_response_only,
    latest_close_evidence,
    stamp_floor,
)

T = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
REPO_ROOT = Path(__file__).resolve().parents[1]


def floor(**kw: Any) -> FloorResult:
    base: dict[str, Any] = {
        "crew_ready": 0, "merged": 0, "waiting_on_owner": 0, "target": 2,
        "basis": "crew_ready", "verdict": "below_floor",
        "ready_prs": (), "merged_prs": (),
    }  # fmt: skip
    base.update(kw)
    return FloorResult(**base)


def evidence(**kw: Any) -> CloseEvidence:
    base: dict[str, Any] = {
        "sprint_number": 3,
        "decision_id": "prior-decision",
        "floor": floor(),
        "kpi_deltas": ({"kpi": "rework_rate", "start": 0.4, "latest": 0.5},),
        "sprint_review": "answered",
        "close_assessment": "Sprint 3 closed below its delivery floor.",
    }
    base.update(kw)
    return CloseEvidence(**base)


def _plan(*items: PlanItem, **kw: Any) -> StructuredSprintPlan:
    return StructuredSprintPlan(goal="g", features=list(items), **kw)


# --- PlanItem / plan fields -------------------------------------------------------


def test_addresses_floor_and_floor_response_parsing() -> None:
    assert PlanItem(title="x", addresses_floor=3).addresses_floor == "3"
    assert PlanItem(title="x", addresses_floor=" Sprint 3 ").addresses_floor == "Sprint 3"
    assert PlanItem(title="x", addresses_floor=True).addresses_floor == "prior"
    assert PlanItem(title="x", addresses_floor="").addresses_floor is None
    assert PlanItem(title="x").addresses_floor is None
    plan = StructuredSprintPlan.model_validate_json(
        '{"goal": "g", "features": [{"title": "x", "addresses_floor": 3}],'
        ' "floor_response": "shortfall was a one-off"}'
    )
    assert plan.features[0].addresses_floor == "3"
    assert plan.floor_response == "shortfall was a one-off"
    # malformed response is dropped, never a failed plan
    bad = StructuredSprintPlan.model_validate({"goal": "g", "floor_response": ["nope"]})
    assert bad.floor_response == ""


def test_proposal_rendering_shows_order_response_and_stamps() -> None:
    plan = _plan(
        PlanItem(title="fix the shortfall", addresses_floor=3),
        floor_response="Also noting: the shortfall was the holiday week.",
    )
    md = plan.render_markdown()
    assert "_addresses floor_: 3" in md
    assert "### Prior sprint floor response" in md
    assert "the shortfall was the holiday week" in md
    stamped = stamp_floor(_plan(PlanItem(title="unrelated")), evidence())
    md2 = stamped.render_markdown()
    assert "### Prior sprint floor not addressed" in md2
    assert UNANSWERED_STAMP in md2


# --- the consumption rule -----------------------------------------------------------


def test_below_floor_prior_unanswered_is_a_violation() -> None:
    plan = _plan(PlanItem(title="unrelated"))
    [v] = floor_violations(plan, evidence())
    assert "below floor" in v and "addresses_floor" in v and "floor_response" in v


def test_below_floor_prior_answered_by_order_passes() -> None:
    ev = evidence()
    by_number = _plan(PlanItem(title="make up the shortfall", addresses_floor=3))
    assert floor_violations(by_number, ev) == []
    assert has_floor_order(by_number, ev)
    by_label = _plan(PlanItem(title="make it up", addresses_floor="Sprint 3"))
    assert floor_violations(by_label, ev) == []
    # an order naming a DIFFERENT sprint does not answer this prior result
    other = _plan(PlanItem(title="for another sprint", addresses_floor=2))
    assert floor_violations(other, ev) != []
    # a subtask naming it counts too
    parent = PlanItem(title="parent", subtasks=[PlanItem(title="sub", addresses_floor=3)])
    assert floor_violations(_plan(parent), ev) == []


def test_below_floor_prior_answered_by_po_response_passes() -> None:
    plan = _plan(
        PlanItem(title="unrelated"),
        floor_response="The shortfall was one sick week; the backlog is already queued.",
    )
    assert floor_violations(plan, evidence()) == []
    assert is_response_only(plan, evidence())


def test_waived_prior_is_inert() -> None:
    ev = evidence(floor=floor(verdict="waived", waiver_reason="owner excused it"))
    plan = _plan(PlanItem(title="unrelated"))
    assert floor_violations(plan, ev) == []
    assert stamp_floor(plan, ev) is plan


def test_met_prior_is_inert() -> None:
    ev = evidence(floor=floor(verdict="met", crew_ready=2))
    assert floor_violations(_plan(PlanItem(title="x")), ev) == []


def test_no_prior_sprint_is_inert() -> None:
    plan = _plan(PlanItem(title="unrelated"))
    assert floor_violations(plan, None) == []
    assert stamp_floor(plan, None) is plan
    assert close_evidence_block(None) == ""


def test_unanswered_after_retry_is_stamped_not_dropped() -> None:
    plan = _plan(PlanItem(title="unrelated"))
    stamped = stamp_floor(plan, evidence())
    assert stamped.floor_unaddressed == [UNANSWERED_STAMP]
    assert stamped.floor_answer == "unanswered"
    assert stamped.floor_response_only is False
    # the plan keeps its items — stamped, never dropped
    assert stamped.total_items() == 1


# --- D16 Phase A: a response counts as green ONCE -----------------------------------


def test_first_response_only_answer_counts_green_once() -> None:
    ev = evidence(prior_response_only=False)
    plan = _plan(PlanItem(title="x"), floor_response="acknowledged, one-off cause")
    assert floor_violations(plan, ev) == []
    stamped = stamp_floor(plan, ev)
    # green, and the answer is recorded as a response (the record the
    # next sprint's evidence reads to spend the once-only token)
    assert stamped.floor_answer == "response"
    assert stamped.floor_response_only is False
    assert stamped.floor_unaddressed == []


def test_second_consecutive_response_only_is_stamped_response_only() -> None:
    ev = evidence(prior_response_only=True)
    plan = _plan(PlanItem(title="x"), floor_response="acknowledged again")
    [v] = floor_violations(plan, ev)
    assert "already counted as green once" in v
    stamped = stamp_floor(plan, ev)
    assert stamped.floor_response_only is True
    assert stamped.floor_answer == "response"
    md = stamped.render_markdown()
    assert "### Prior sprint floor: response-only" in md
    assert "response-only" in md


def test_second_consecutive_answered_by_order_is_not_response_only() -> None:
    ev = evidence(prior_response_only=True)
    plan = _plan(
        PlanItem(title="do the remediation", addresses_floor=3),
        floor_response="and here is the context",
    )
    assert floor_violations(plan, ev) == []
    stamped = stamp_floor(plan, ev)
    assert stamped.floor_answer == "order"
    assert stamped.floor_response_only is False


# --- the close-evidence block ---------------------------------------------------------


def test_context_block_carries_every_evidence_piece() -> None:
    block = close_evidence_block(evidence())
    assert "below_floor" in block
    assert "0 crew-ready of a target of 2" in block
    assert "rework_rate: 0.4 -> 0.5" in block  # KPI deltas from the close report
    assert "Sprint review: answered" in block
    assert "Lead close assessment: Sprint 3 closed below its delivery floor." in block
    assert "MUST answer" in block
    ctx = _sprint_context_block(4, floor_note=block)
    assert "## Prior sprint close evidence" in ctx
    # a waived prior shows the waiver and imposes no MUST
    waived = close_evidence_block(
        evidence(floor=floor(verdict="waived", waiver_reason="owner excused it"))
    )
    assert "Waived by the owner: owner excused it" in waived
    assert "MUST answer" not in waived


# --- assembling evidence from records ---------------------------------------------------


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


def _records(d: Decision, result: FloorResult, *, closed: bool = True) -> tuple[Any, Any]:
    f_entry = floor_entry(
        result, tenant_id=T, project="demo", decision_id=d.id,
        sprint_number=d.sprint_number, closed=closed, sequence=0, now=NOW,
    )  # fmt: skip
    snap = build_lead_snapshot(
        decision=d,
        floor=result,
        closed=closed,
        tasks=[],
        questions=[],
        kpi_deltas=[{"kpi": "rework_rate", "start": 0.4, "latest": 0.5}],
    )
    l_entry = lead_entry(
        snap, tenant_id=T, project="demo", decision_id=d.id,
        sprint_number=d.sprint_number, sequence=0, now=NOW,
    )  # fmt: skip
    return f_entry, l_entry


def test_latest_evidence_reads_floor_and_lead_records() -> None:
    d2, d3 = decision(2), decision(3)
    f2, l2 = _records(d2, floor(verdict="met", crew_ready=2))
    f3, l3 = _records(d3, floor())
    ev = latest_close_evidence(
        decisions=[d2, d3],
        floor_entries=[f2, f3],
        lead_entries=[l2, l3],
        current_sprint_number=4,
        project="demo",
        tenant_id=T,
    )
    assert ev is not None
    assert ev.sprint_number == 3 and ev.decision_id == str(d3.id)
    assert ev.floor is not None and ev.floor.verdict == "below_floor"
    assert ev.kpi_deltas == ({"kpi": "rework_rate", "start": 0.4, "latest": 0.5},)
    assert ev.close_assessment is not None and "below its delivery floor" in ev.close_assessment
    assert ev.prior_response_only is False
    # planning the prior sprint itself sees the sprint before it
    ev3 = latest_close_evidence(
        decisions=[d2, d3], floor_entries=[f2, f3], lead_entries=[l2, l3],
        current_sprint_number=3, project="demo", tenant_id=T,
    )  # fmt: skip
    assert ev3 is not None and ev3.sprint_number == 2 and ev3.verdict == "met"


def test_latest_evidence_first_sprint_and_missing_records_are_none() -> None:
    d1 = decision(1)
    assert (
        latest_close_evidence(
            decisions=[d1],
            floor_entries=[],
            current_sprint_number=2,
            project="demo",
            tenant_id=T,
        )
        is None
    )
    # another project's records do not leak in
    d3 = decision(3)
    f3, _l3 = _records(d3, floor())
    assert (
        latest_close_evidence(
            decisions=[d3],
            floor_entries=[f3],
            current_sprint_number=4,
            project="other",
            tenant_id=T,
        )
        is None
    )
    # the never-raises wrapper agrees
    assert (
        close_evidence_for(
            decisions=[d3],
            floor_entries=[f3],
            current_sprint_number=4,
            project="demo",
            tenant_id=T,
        )
        is not None
    )


def test_latest_evidence_spends_the_response_only_token() -> None:
    # Sprint 2 below floor; sprint 3's plan answered it response-only and
    # sprint 3 also closed below floor → sprint 4's evidence carries the
    # spent token.
    d2, d3 = decision(2), decision(3)
    d3.structured_plan = _plan(PlanItem(title="x"), floor_response="one-off, no order needed")
    # the stamped record of that answer (what planning writes at stamp time)
    d3.structured_plan = stamp_floor(d3.structured_plan, evidence(sprint_number=2))
    f2, _ = _records(d2, floor())
    f3, _ = _records(d3, floor())
    ev = latest_close_evidence(
        decisions=[d2, d3], floor_entries=[f2, f3],
        current_sprint_number=4, project="demo", tenant_id=T,
    )  # fmt: skip
    assert ev is not None and ev.prior_response_only is True
    # …and an order-answering sprint 3 plan would not have spent it
    d3.structured_plan = _plan(PlanItem(title="remediate", addresses_floor=2))
    ev2 = latest_close_evidence(
        decisions=[d2, d3], floor_entries=[f2, f3],
        current_sprint_number=4, project="demo", tenant_id=T,
    )  # fmt: skip
    assert ev2 is not None and ev2.prior_response_only is False


# --- terminal receipts only: provisional snapshots are not evidence -------------------


def _evidence_for(decisions_: list[Decision], entries: list[Any], current: int = 4) -> Any:
    return latest_close_evidence(
        decisions=decisions_,
        floor_entries=entries,
        current_sprint_number=current,
        project="demo",
        tenant_id=T,
    )


def test_latest_evidence_in_window_below_after_closed_met_is_none() -> None:
    # (a) Sprint 2 closed met; sprint 3's latest record is an in-window
    # below-floor snapshot (closed=false) → sprint 4 gets NO evidence:
    # the snapshot is not a closed miss, and there is no fallback to
    # sprint 2 either.
    d2, d3 = decision(2), decision(3)
    f2, _ = _records(d2, floor(verdict="met", crew_ready=2), closed=True)
    f3, _ = _records(d3, floor(), closed=False)
    assert _evidence_for([d2, d3], [f2, f3]) is None


def test_latest_evidence_in_window_met_after_closed_below_is_none() -> None:
    # (b) Reverse fixture: sprint 2 closed below floor; sprint 3's
    # in-window snapshot reads met (closed=false) → still inert.
    d2, d3 = decision(2), decision(3)
    f2, _ = _records(d2, floor(), closed=True)
    f3, _ = _records(d3, floor(verdict="met", crew_ready=2), closed=False)
    assert _evidence_for([d2, d3], [f2, f3]) is None


def test_latest_evidence_terminal_met_after_closed_below_binds_to_prior() -> None:
    # (c) Sprint 2 closed below; sprint 3 closed met → evidence is
    # sprint 3's terminal met (terminal binding still works).
    d2, d3 = decision(2), decision(3)
    f2, _ = _records(d2, floor(), closed=True)
    f3, _ = _records(d3, floor(verdict="met", crew_ready=2), closed=True)
    ev = _evidence_for([d2, d3], [f2, f3])
    assert ev is not None and ev.sprint_number == 3 and ev.verdict == "met"


def test_latest_evidence_terminal_below_floor_still_produces_evidence() -> None:
    # (e) A below-floor TERMINAL prior still obliges the next plan.
    d2, d3 = decision(2), decision(3)
    f2, _ = _records(d2, floor(verdict="met", crew_ready=2), closed=True)
    f3, _ = _records(d3, floor(), closed=True)
    ev = _evidence_for([d2, d3], [f2, f3])
    assert ev is not None and ev.sprint_number == 3 and ev.verdict == "below_floor"
    assert ev.needs_answer is True


def test_latest_evidence_missing_close_on_prior_is_none() -> None:
    # The immediate prior sprint has no floor entry at all (missing
    # close) → inert, with no fallback to sprint 2's closed miss.
    d2, d3 = decision(2), decision(3)
    f2, _ = _records(d2, floor(), closed=True)
    assert _evidence_for([d2, d3], [f2]) is None


def test_latest_evidence_uses_latest_terminal_entry_not_later_snapshot() -> None:
    # Sprint 3 wrote an in-window snapshot, then its terminal receipt:
    # the terminal receipt is the evidence.
    d3 = decision(3)
    f_snap, _ = _records(d3, floor(), closed=False)
    f_term = floor_entry(
        floor(verdict="met", crew_ready=2), tenant_id=T, project="demo",
        decision_id=d3.id, sprint_number=3, closed=True, sequence=1, now=NOW,
    )  # fmt: skip
    ev = _evidence_for([d3], [f_snap, f_term])
    assert ev is not None and ev.sprint_number == 3 and ev.verdict == "met"


def test_latest_evidence_response_only_token_needs_terminal_before() -> None:
    # D16: sprint 3's plan was response-only, but the sprint before it
    # (sprint 2) has only an in-window below-floor snapshot — no
    # terminal receipt — so the once-only token is NOT spent.
    d2, d3 = decision(2), decision(3)
    d3.structured_plan = _plan(PlanItem(title="x"), floor_response="one-off, no order needed")
    d3.structured_plan = stamp_floor(d3.structured_plan, evidence(sprint_number=2))
    f2, _ = _records(d2, floor(), closed=False)
    f3, _ = _records(d3, floor(), closed=True)
    ev = _evidence_for([d2, d3], [f2, f3])
    assert ev is not None and ev.prior_response_only is False


# --- the planning pipeline: violation → retry → stamp --------------------------------


def _crew(monkeypatch: pytest.MonkeyPatch, first: str, retry: str) -> Any:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **kwargs: first)
    seen: dict[str, Any] = {}

    def fake_retry(**kwargs: Any) -> str:
        seen["violations"] = kwargs["violations"]
        seen["floor_note"] = kwargs.get("floor_note", "")
        return retry

    monkeypatch.setattr(planning, "_retry_manager_synthesis", fake_retry)
    return manifest, seen


def test_missing_answer_triggers_retry_and_retry_can_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = '{"goal":"g","docs":[{"title":"Unrelated docs"}]}'
    retry = (
        '{"goal":"g","docs":[{"title":"Unrelated docs"}],'
        '"features":[{"title":"Make up the shortfall","addresses_floor":3}]}'
    )
    manifest, seen = _crew(monkeypatch, first, retry)
    decision = run_planning_crew(manifest, dry_run=False, api_key="test", close_evidence=evidence())
    assert any("below floor" in v for v in seen["violations"])
    assert "below_floor" in seen["floor_note"]  # the crew saw the close evidence
    plan = decision.structured_plan
    assert plan is not None
    assert plan.floor_unaddressed == [] and plan.floor_answer == "order"


def test_still_unanswered_after_retry_is_stamped_not_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = '{"goal":"g","docs":[{"title":"Unrelated docs"}]}'
    manifest, _seen = _crew(monkeypatch, text, text)
    decision = run_planning_crew(manifest, dry_run=False, api_key="test", close_evidence=evidence())
    plan = decision.structured_plan
    assert plan is not None
    assert plan.floor_unaddressed == [UNANSWERED_STAMP]
    assert decision.diff_or_plan is not None
    assert "Prior sprint floor not addressed" in decision.diff_or_plan
    assert UNANSWERED_STAMP in decision.diff_or_plan


def test_response_only_retry_on_second_consecutive_is_stamped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = '{"goal":"g","docs":[{"title":"Docs"}],"floor_response":"acknowledged"}'
    manifest, seen = _crew(monkeypatch, text, text)
    decision = run_planning_crew(
        manifest, dry_run=False, api_key="test",
        close_evidence=evidence(prior_response_only=True),
    )  # fmt: skip
    assert any("already counted as green once" in v for v in seen["violations"])
    plan = decision.structured_plan
    assert plan is not None and plan.floor_response_only is True
    assert decision.diff_or_plan is not None
    assert "response-only" in decision.diff_or_plan


def test_goal_enforcement_stripping_floor_order_restamps_against_final_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Dot's fixture at the real entry point: the retry returns one
    # high-risk addresses_floor order plus one unrelated low-risk doc,
    # under an UNCONFIRMED goal with a prior closed below-floor close.
    # enforce_goal strips the high-risk order, so the persisted stamp
    # must be taken against the final retained plan — not claim
    # floor_answer="order" for an order the plan no longer contains.
    text = (
        '{"goal":"g","features":[{"title":"Make up the shortfall",'
        '"addresses_floor":3,"risk":"high"}],'
        '"docs":[{"title":"Unrelated docs","risk":"low"}]}'
    )
    manifest, _seen = _crew(monkeypatch, text, text)
    goal = SettledGoal(sprint=4, text="g", source="unconfirmed")
    decision = run_planning_crew(
        manifest, dry_run=False, api_key="test", close_evidence=evidence(), goal=goal
    )
    plan = decision.structured_plan
    assert plan is not None
    assert plan.total_items() == 1
    assert plan.docs[0].title == "Unrelated docs"
    assert plan.features == []
    assert plan.floor_answer != "order"
    assert plan.floor_answer == "unanswered"
    assert plan.floor_unaddressed == [UNANSWERED_STAMP]


def test_no_close_evidence_means_no_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    monkeypatch.setattr(
        planning,
        "_run_debate_planning_pipeline",
        lambda **kwargs: '{"goal":"g","docs":[{"title":"Guide"}]}',
    )
    decision = run_planning_crew(manifest, dry_run=False, api_key="test")
    assert decision.structured_plan is not None
    assert decision.structured_plan.floor_unaddressed == []
    assert decision.structured_plan.floor_answer is None
