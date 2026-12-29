"""In-window steering (crew-lead-loop task 3, design D3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from minions.activity import ActivityEntry
from minions.crews.refinement import create_task_for_item
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, WorkCheck
from minions.models.task import Task
from minions.onboarding.profile import ProjectProfile
from minions.questions.store import QuestionStore
from minions.sprint_audit.floor import FloorResult
from minions.sprint_audit.lead import LeadDecision, append_decision_entry
from minions.sprint_audit.steering import (
    SteeringCandidate,
    attempt_steering,
    evaluate_steering,
    fits_remaining_window,
    past_midpoint,
    steering_count,
    steering_trigger,
)
from minions.sprints.window import SprintWindow
from minions.tasks.store import TaskStore

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
TENANT = "11111111-1111-1111-1111-111111111111"
# A 168h window: start 100h ago, midpoint 16h ago, 68h remaining.
WINDOW = SprintWindow(NOW - timedelta(hours=100), NOW + timedelta(hours=68))
EARLY_WINDOW = SprintWindow(NOW - timedelta(hours=10), NOW + timedelta(hours=158))
ENDED_WINDOW = SprintWindow(NOW - timedelta(hours=200), NOW - timedelta(hours=32))
SHORT_WINDOW = SprintWindow(NOW - timedelta(hours=20), NOW + timedelta(hours=4))


def _decision(**over: Any) -> Decision:
    fields: dict[str, Any] = {
        "project": "demo",
        "type": DecisionType.FEATURE,
        "summary": "Sprint proposal",
        "rationale": "r",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@demo",
        "status": DecisionStatus.EXECUTED,
        "sprint_number": 2,
        "tenant_id": TENANT,
        "created_at": NOW - timedelta(hours=102),
        "resolved_at": NOW - timedelta(hours=100),
    }
    fields.update(over)
    return Decision(**fields)


def _floor(**kw: Any) -> FloorResult:
    base: dict[str, Any] = {
        "crew_ready": 0, "merged": 0, "waiting_on_owner": 0, "target": 2,
        "basis": "crew_ready", "verdict": "below_floor",
    }  # fmt: skip
    base.update(kw)
    return FloorResult(**base)


def _profile() -> ProjectProfile:
    return ProjectProfile(
        project="demo", source_kind="github", source_path="/repo", repo="acme/demo"
    )


def _candidate(**item_kw: Any) -> SteeringCandidate:
    fields: dict[str, Any] = {
        "title": "Add the widget helper",
        "rationale": "From the owner's backlog",
        "acceptance_criteria": "the helper exists and its check passes",
        "estimated_effort": "s",
        "files": ["src/a.py"],
        "adds_symbols": ["MakeWidget"],
        "checks": [WorkCheck(kind="exports", arg="MakeWidget")],
    }
    fields.update(item_kw)
    return SteeringCandidate(
        item=PlanItem(**fields), category="feature", source="backlog", source_ref="#7"
    )


def _task(d: Decision, **kw: Any) -> Task:
    fields: dict[str, Any] = {
        "decision_id": d.id, "project": d.project, "sprint_number": d.sprint_number,
        "category": "feature", "title": "Planned work", "description": "d",
        "owner_role": "engineer", "owner_agent_id": "engineer@demo",
        "estimated_effort": "m", "status": "queued", "payload": {},
    }  # fmt: skip
    fields.update(kw)
    return Task(**fields)


class World:
    """A steering sweep over a real task store, with lead decisions
    recorded through the real ``append_decision_entry`` dedupe seam."""

    def __init__(self, tmp_path: Path) -> None:
        self.tasks = TaskStore(tmp_path / "tasks.json")
        self.questions = QuestionStore(tmp_path / "questions.json")
        self.decision = _decision()
        self.saved_decisions: list[Decision] = []
        self.lead_records: list[ActivityEntry] = []
        self.floor = _floor()
        self.window: SprintWindow | None = WINDOW
        self.candidates: list[SteeringCandidate] = [_candidate()]

    def record_decision(self, event: LeadDecision) -> Any:
        entry = append_decision_entry(
            record=self.lead_records.append,
            history=self.lead_records,
            tenant_id=TENANT,
            project="demo",
            decision_id=self.decision.id,
            sprint_number=self.decision.sprint_number,
            decision_event=event,
            now=NOW,
        )
        return entry

    def recorded(self) -> list[LeadDecision]:
        from minions.sprint_audit.lead import emitted_decisions

        return emitted_decisions(self.lead_records)

    def attempt(self, tasks: list[Task] | None = None, **kw: Any) -> Any:
        base: dict[str, Any] = {
            "window": self.window,
            "candidates": self.candidates,
            "profile": _profile(),
            "create_task": lambda d, item, category: create_task_for_item(
                d, item=item, category=category, task_store=self.tasks
            ),
            "save_task": self.tasks.save,
            "save_decision": self.saved_decisions.append,
            "record_decision": self.record_decision,
            "now": NOW,
        }
        base.update(kw)
        sprint_tasks = tasks if tasks is not None else self.tasks.list_by_decision(self.decision.id)
        return attempt_steering(self.decision, self.floor, sprint_tasks, **base)

    def evaluate(self, **kw: Any) -> Any:
        base: dict[str, Any] = {
            "decisions": [self.decision],
            "tasks_for": lambda d: self.tasks.list_by_decision(d.id),
            "window_for": lambda d: self.window,
            "floor_for": lambda d: self.floor,
            "candidates_for": lambda d: self.candidates,
            "profile_for": lambda d: _profile(),
            "create_task": lambda d, item, category: create_task_for_item(
                d, item=item, category=category, task_store=self.tasks
            ),
            "save_task": self.tasks.save,
            "save_decision": self.saved_decisions.append,
            "record_decision_for": lambda d: self.record_decision,
            "now": NOW,
        }
        base.update(kw)
        return evaluate_steering(**base)


# ---- trigger math, incl. the first-sprint pro-rate --------------------------------


def test_trigger_math() -> None:
    # Past midpoint, zero of 2: triggers.
    assert past_midpoint(WINDOW, NOW)
    assert steering_trigger(_floor(), WINDOW, NOW)
    # At exactly half the target (1 of 2) it does NOT trigger: the
    # count must be UNDER half.
    assert not steering_trigger(_floor(crew_ready=1), WINDOW, NOW)
    # Before the midpoint even a zero count does not trigger.
    assert not past_midpoint(EARLY_WINDOW, NOW)
    assert not steering_trigger(_floor(), EARLY_WINDOW, NOW)
    # The merged basis counts merged, not crew_ready.
    merged_floor = _floor(basis="merged", crew_ready=2, merged=0)
    assert steering_trigger(merged_floor, WINDOW, NOW)
    assert not steering_trigger(_floor(basis="merged", crew_ready=0, merged=1), WINDOW, NOW)


def test_trigger_first_sprint_pro_rate() -> None:
    # A one-order first sprint (target 1) steers on a zero count at
    # midpoint — 0 is under half of 1 — and not once it has its order.
    assert steering_trigger(_floor(target=1), WINDOW, NOW)
    assert not steering_trigger(_floor(target=1, crew_ready=1), WINDOW, NOW)


def test_no_steering_after_window_end(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.window = ENDED_WINDOW
    assert not steering_trigger(w.floor, ENDED_WINDOW, NOW)
    outcome = w.attempt()
    assert outcome.status == "window_closed"
    assert w.evaluate() == []
    assert w.tasks.list_by_decision(w.decision.id) == []
    assert w.lead_records == []


# ---- a gate-passing addition is appended and recorded -------------------------------


def test_gate_passing_addition_is_appended_and_recorded(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.tasks.save(_task(w.decision))
    outcomes = w.evaluate()
    assert [o.status for o in outcomes] == ["steered"]
    tasks = w.tasks.list_by_decision(w.decision.id)
    assert len(tasks) == 2
    added = next(t for t in tasks if t.payload.get("steering"))
    assert added.title == "Add the widget helper"
    assert added.status in ("queued", "unassigned")
    # The work-order stamp (#663): a real, dispatchable work order.
    order = added.payload["work_order"]
    assert order["files"] == ["src/a.py"]
    assert [c["kind"] for c in order["checks"]] == ["exports"]
    assert added.payload["steering_source"] == "backlog"
    assert added.payload["steering_source_ref"] == "#7"
    assert steering_count(w.decision, tasks) == 1
    # The decision is on the lead record, emitted by the deciding path.
    kinds = [(d.kind, d.object.get("task_id")) for d in w.recorded()]
    assert ("steering_addition", str(added.id)) in kinds


def test_candidate_must_fit_the_remaining_window_budget(tmp_path: Path) -> None:
    big = PlanItem(title="Huge", estimated_effort="xl", files=["src/a.py"])
    small = PlanItem(title="Small", estimated_effort="s", files=["src/a.py"])
    # SHORT_WINDOW has 4h left: neither an xl (64h) nor an s (8h) fits.
    assert not fits_remaining_window(big, SHORT_WINDOW, NOW)
    assert not fits_remaining_window(small, SHORT_WINDOW, NOW)
    assert fits_remaining_window(small, WINDOW, NOW)  # 68h left
    w = World(tmp_path)
    w.window = SHORT_WINDOW
    w.floor = _floor()  # past SHORT_WINDOW's midpoint, zero count: triggered
    outcome = w.attempt()
    assert outcome.status == "declined"
    assert "remaining window budget" in (outcome.reason or "")
    assert w.tasks.list_by_decision(w.decision.id) == []
    assert [d.kind for d in w.recorded()] == [
        "steering_declined",
        "below_floor_trend_exception",
    ]


# ---- a gate-failing candidate: no append, trend exception ----------------------------


def test_gate_failing_candidate_not_appended_and_exception_recorded(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    w.candidates = [
        SteeringCandidate(
            item=PlanItem(
                title="Use the ghost helper",
                files=["src/a.py"],
                symbols=["Ghost"],
                checks=[WorkCheck(kind="base_tests_pass")],
            ),
            source="backlog",
            source_ref="#9",
        )
    ]
    outcome = w.attempt(symbol_lookup=lambda name: False if name == "Ghost" else None)
    assert outcome.status == "declined"
    assert "Ghost" in (outcome.reason or "")
    assert w.tasks.list_by_decision(w.decision.id) == []  # nothing appended
    recorded = w.recorded()
    assert [d.kind for d in recorded] == [
        "steering_declined",
        "below_floor_trend_exception",
    ]
    exception = recorded[1]
    assert exception.object["basis"] == "crew_ready"
    assert exception.object["basis_count"] == 0
    assert exception.object["target"] == 2
    # A repeat sweep re-records nothing: the recorder dedupes by identity.
    again = w.attempt(symbol_lookup=lambda name: False if name == "Ghost" else None)
    assert again.status == "declined"
    assert len(w.lead_records) == 2


def test_no_candidate_records_the_trend_exception(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.candidates = []
    outcome = w.attempt()
    assert outcome.status == "declined"
    assert [d.kind for d in w.recorded()] == [
        "steering_declined",
        "below_floor_trend_exception",
    ]


# ---- cap of one per sprint, across sweeps ----------------------------------------------


def test_cap_of_one_per_sprint_enforced_across_sweeps(tmp_path: Path) -> None:
    w = World(tmp_path)
    first = w.evaluate()
    assert [o.status for o in first] == ["steered"]
    # The floor count is still zero on the next sweep (the steering
    # order has not landed yet): the trigger still fires, but the cap
    # holds and nothing more is appended or recorded.
    second = w.evaluate()
    assert [o.status for o in second] == ["capped"]
    tasks = w.tasks.list_by_decision(w.decision.id)
    assert len([t for t in tasks if t.payload.get("steering")]) == 1
    assert [d.kind for d in w.recorded()] == ["steering_addition"]


# ---- blocked orders keep the replan path ------------------------------------------------


def test_blocked_orders_keep_the_replan_path(tmp_path: Path) -> None:
    w = World(tmp_path)
    blocked = w.tasks.save(_task(w.decision, status="blocked"))
    outcome = w.attempt()
    assert outcome.status == "blocked"
    assert "replan" in (outcome.reason or "")
    # No steering order appended, no trend exception: the replan is
    # the action for a blocked order, and it is untouched.
    assert w.tasks.list_by_decision(w.decision.id) == [blocked]
    assert [d.kind for d in w.recorded()] == ["steering_declined"]


# ---- no owner question filed mid-window ----------------------------------------------------


def test_no_owner_question_filed_mid_window(tmp_path: Path) -> None:
    w = World(tmp_path)
    # Both the steered and the declined/exception paths run; neither
    # files any owner question (the close keeps its floor_waiver ask).
    w.evaluate()
    (tmp_path / "second").mkdir()
    w2 = World(tmp_path / "second")
    w2.candidates = []
    w2.evaluate()
    assert w.questions.list_all() == []
    assert w2.questions.list_all() == []
    assert all(d.kind != "floor_waiver" for d in w.recorded() + w2.recorded())


# ---- the lead record derives the addition too ----------------------------------------------


def test_lead_snapshot_derives_the_steering_decision_from_the_task(
    tmp_path: Path,
) -> None:
    from minions.sprint_audit.lead import build_lead_snapshot

    w = World(tmp_path)
    w.evaluate()
    tasks = w.tasks.list_by_decision(w.decision.id)
    snap = build_lead_snapshot(
        decision=w.decision, floor=w.floor, closed=False, tasks=tasks, questions=[]
    )
    steering = [d for d in snap.decisions if d.kind == "steering_addition"]
    assert len(steering) == 1
    assert steering[0].object["source"] == "backlog"
    assert steering[0].object["source_ref"] == "#7"
