"""War Room mode, chunk 2: priority labels (openspec war-room-mode D2, D3; #178)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.crews import engineer, planning
from minions.crews.planning import run_planning_crew
from minions.crews.refinement import refine_decision
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.models.task import Task
from minions.tasks.store import TaskStore
from minions.war_room.models import WarRoom
from minions.war_room.priority import (
    GITHUB_LABELS,
    enforce_labels,
    highest,
    label_violations,
    live_room_for,
    outcome_terms,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
TENANT = "00000000-0000-4000-8000-0000000000aa"


def _room(project: str = "Demo", outcome: str = "Checkout works on mobile Safari") -> WarRoom:
    return WarRoom(
        tenant_id=TENANT,
        project=project,
        outcome=outcome,
        ends_at=NOW + timedelta(hours=48),
        declared_by="owner",
        created_at=NOW,
    )


def _plan(**labels: str | None) -> StructuredSprintPlan:
    def item(title: str, **kw: Any) -> PlanItem:
        return PlanItem(title=title, war_room_priority=labels.get(title), **kw)

    return StructuredSprintPlan(
        goal="g",
        features=[
            item("Fix checkout button on mobile Safari"),
            item("Add dark mode"),
        ],
        bugs=[item("Payment form loses focus", rationale="blocks the checkout fix")],
        docs=[item("Update runbook")],
    )


class _Store:
    def __init__(self, room: WarRoom | None = None, error: Exception | None = None) -> None:
        self.room, self.error = room, error

    def live(self, tenant_id: str, now: datetime | None = None) -> WarRoom | None:
        if self.error:
            raise self.error
        return self.room if self.room and self.room.tenant_id == tenant_id else None


# ---- the labels ------------------------------------------------------------


def test_outcome_terms_keep_the_subject_and_drop_filler() -> None:
    assert outcome_terms("Checkout works on mobile Safari") == {"checkout", "mobile", "safari"}


def test_plan_items_accept_upper_case_labels_and_drop_unknown_ones() -> None:
    assert PlanItem(title="a", war_room_priority="P0").war_room_priority == "p0"
    assert PlanItem(title="a", war_room_priority=" p1 ").war_room_priority == "p1"
    assert PlanItem(title="a", war_room_priority="urgent").war_room_priority is None
    assert PlanItem(title="a").war_room_priority is None


def test_label_violations_name_unlabelled_items_missing_p0_and_off_topic_p0() -> None:
    room = _room()
    unlabelled = label_violations(_plan(), room)
    assert any("missing on" in v and "Add dark mode" in v for v in unlabelled)
    assert any("no p0 item" in v for v in unlabelled)

    off_topic = label_violations(
        _plan(
            **{
                "Fix checkout button on mobile Safari": "p0",
                "Add dark mode": "p0",
                "Payment form loses focus": "p1",
                "Update runbook": "p2",
            }
        ),
        room,
    )
    assert off_topic == [
        "war room: p0 items must say what part of 'Checkout works on mobile Safari' "
        "they deliver: Add dark mode"
    ]


def test_well_labelled_plan_has_no_violations() -> None:
    plan = _plan(
        **{
            "Fix checkout button on mobile Safari": "p0",
            "Add dark mode": "p2",
            "Payment form loses focus": "p1",
            "Update runbook": "p2",
        }
    )
    assert label_violations(plan, _room()) == []


def test_enforce_demotes_free_p0s_and_labels_everything() -> None:
    plan = _plan(**{"Fix checkout button on mobile Safari": "p0", "Add dark mode": "p0"})
    plan.features[1].subtasks = [PlanItem(title="Theme tokens")]
    plan.bugs[0].subtasks = [
        PlanItem(title="Focus trap"),
        PlanItem(title="x", war_room_priority="p2"),
    ]
    plan.bugs[0].war_room_priority = "p1"

    out, notes = enforce_labels(plan, _room())

    labels = {i.title: i.war_room_priority for i in out.features + out.bugs + out.docs}
    assert labels == {
        "Fix checkout button on mobile Safari": "p0",
        "Add dark mode": "p2",
        "Payment form loses focus": "p1",
        "Update runbook": "p2",
    }
    assert notes == ["demoted to p2 (doesn't mention the outcome): Add dark mode"]
    # Subtasks inherit their parent's (final) label unless they carry one.
    assert out.features[1].subtasks[0].war_room_priority == "p2"
    assert [s.war_room_priority for s in out.bugs[0].subtasks] == ["p1", "p2"]
    # The input plan is not mutated.
    assert plan.features[1].war_room_priority == "p0"
    assert highest(out) == "p0"
    assert highest(_plan()) is None


def test_markdown_shows_the_label() -> None:
    out, _ = enforce_labels(_plan(**{"Fix checkout button on mobile Safari": "p0"}), _room())
    md = out.render_markdown()
    assert "- P0 **Fix checkout button on mobile Safari**" in md
    assert "- P2 **Add dark mode**" in md
    assert "P0" not in _plan().render_markdown()


# ---- which war room applies ------------------------------------------------


def test_live_room_for_matches_tenant_and_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    store = _Store(_room())
    assert live_room_for("Demo", TENANT, store=store) is not None
    assert live_room_for("Other", TENANT, store=store) is None
    # No tenant at all (founder id unset): no war room.
    assert live_room_for("Demo", None, store=store) is None
    # The founder's projects resolve through MINIONS_FOUNDER_TENANT_ID.
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", TENANT)
    assert live_room_for("Demo", None, store=store) is not None


def test_live_room_for_never_blocks_planning() -> None:
    assert live_room_for("Demo", TENANT, store=_Store(error=RuntimeError("no table"))) is None


# ---- planning ----------------------------------------------------------------


def test_dry_run_plan_is_labelled_and_stamped() -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    room = _room()
    decision = run_planning_crew(manifest, dry_run=True, war_room=room)
    assert decision.structured_plan is not None
    items = decision.structured_plan.features + decision.structured_plan.docs
    assert items and all(i.war_room_priority is not None for i in items)
    assert decision.war_room_id == str(room.id)


def test_dry_run_ignores_a_war_room_on_another_project() -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    decision = run_planning_crew(manifest, dry_run=True, war_room=_room(project="Other"))
    assert decision.war_room_id is None
    assert decision.war_room_priority is None


def test_live_planning_briefs_checks_and_enforces(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    seen: dict[str, Any] = {}

    def debate(**kwargs: Any) -> str:
        seen["guidance"] = kwargs["manifest"].planning_guidance
        return (
            '{"goal":"g","features":['
            '{"title":"Fix checkout button on mobile Safari","war_room_priority":"P0"},'
            '{"title":"Add dark mode","war_room_priority":"p0"}],'
            '"docs":[{"title":"Update runbook"}]}'
        )

    def retry(**kwargs: Any) -> None:
        seen["violations"] = kwargs["violations"]
        seen["retry_guidance"] = kwargs["guidance"]

    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", debate)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", retry)
    room = _room()
    decision = run_planning_crew(manifest, dry_run=False, api_key="test", war_room=room)

    assert "WAR ROOM IS LIVE" in seen["guidance"]
    assert "Checkout works on mobile Safari" in seen["guidance"]
    assert "WAR ROOM IS LIVE" in seen["retry_guidance"]
    assert any("Add dark mode" in v for v in seen["violations"])
    assert any("Update runbook" in v for v in seen["violations"])

    plan = decision.structured_plan
    assert plan is not None
    assert [i.war_room_priority for i in plan.features] == ["p0", "p2"]
    assert plan.docs[0].war_room_priority == "p2"
    assert decision.war_room_priority == "p0"
    assert decision.war_room_id == str(room.id)
    assert "demoted to p2" in decision.rationale
    # Survives the store round trip (Decisions persist as a JSON payload).
    again = Decision.model_validate(decision.model_dump(mode="json"))
    assert again.war_room_priority == "p0"
    assert again.structured_plan is not None
    assert again.structured_plan.features[0].war_room_priority == "p0"


def test_live_planning_without_a_war_room_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    seen: dict[str, Any] = {}

    def debate(**kwargs: Any) -> str:
        seen["guidance"] = kwargs["manifest"].planning_guidance
        return '{"goal":"g","docs":[{"title":"Add contributing guide"}]}'

    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", debate)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **kwargs: None)
    decision = run_planning_crew(manifest, dry_run=False, api_key="test")
    assert "WAR ROOM" not in (seen["guidance"] or "")
    assert decision.war_room_priority is None and decision.war_room_id is None
    assert decision.structured_plan is not None
    assert decision.structured_plan.docs[0].war_room_priority is None


# ---- tasks and PRs -----------------------------------------------------------


def _sprint(plan: StructuredSprintPlan, room_id: str | None) -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="Sprint 1 proposal for Demo",
        rationale="x",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        status=DecisionStatus.APPROVED,
        sprint_number=1,
        structured_plan=plan,
        war_room_priority=highest(plan),
        war_room_id=room_id,
    )


def test_refinement_stamps_each_task(tmp_path: Path) -> None:
    plan = StructuredSprintPlan(
        goal="g",
        features=[
            PlanItem(
                title="Checkout fix",
                estimated_effort="l",
                war_room_priority="p0",
                subtasks=[
                    PlanItem(title="Button", estimated_effort="s"),
                    PlanItem(title="Docs", estimated_effort="xs", war_room_priority="p2"),
                ],
            ),
        ],
        bugs=[PlanItem(title="Focus bug", estimated_effort="s", war_room_priority="p1")],
    )
    tasks = refine_decision(_sprint(plan, "room-1"), task_store=TaskStore(tmp_path / "t.json"))
    got = {
        t.title: (t.payload.get("war_room_priority"), t.payload.get("war_room_id")) for t in tasks
    }
    assert got == {
        "[Checkout fix] Button": ("p0", "room-1"),
        "[Checkout fix] Docs": ("p2", "room-1"),
        "Focus bug": ("p1", "room-1"),
    }


def test_refinement_outside_a_war_room_adds_nothing(tmp_path: Path) -> None:
    plan = StructuredSprintPlan(goal="g", bugs=[PlanItem(title="Focus bug", estimated_effort="s")])
    tasks = refine_decision(_sprint(plan, None), task_store=TaskStore(tmp_path / "t.json"))
    assert "war_room_priority" not in tasks[0].payload
    assert "war_room_id" not in tasks[0].payload


class _GitHub:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, Any]] = []

    def ensure_label(self, *, name: str, color: str, description: str = "") -> None:
        if self.fail:
            raise RuntimeError("403")
        self.calls.append(("ensure", name))

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.calls.append(("add", (number, labels)))


def _task(priority: str | None) -> Task:
    return Task(
        decision_id=_sprint(StructuredSprintPlan(goal="g"), None).id,
        project="Demo",
        category="bug",
        title="t",
        description="d",
        owner_role="engineer",
        payload={"war_room_priority": priority} if priority else {},
    )


def test_pr_label_comes_from_the_task_then_the_decision() -> None:
    decision = _sprint(StructuredSprintPlan(goal="g"), "room-1")
    decision.war_room_priority = "p0"
    assert engineer.war_room_priority_for(decision, _task("p1")) == "p1"
    assert engineer.war_room_priority_for(decision, _task(None)) == "p0"
    assert engineer.war_room_priority_for(decision, _task("bogus")) == "p0"
    decision.war_room_priority = None
    assert engineer.war_room_priority_for(decision, None) is None


def test_engineer_labels_the_pr_and_a_label_failure_is_harmless() -> None:
    decision = _sprint(StructuredSprintPlan(goal="g"), "room-1")
    gh = _GitHub()
    engineer._label_war_room_pr(gh, 42, decision=decision, task=_task("p1"))  # type: ignore[arg-type]
    name = GITHUB_LABELS["p1"][0]
    assert gh.calls == [("ensure", name), ("add", (42, [name]))]

    unlabelled = _GitHub()
    engineer._label_war_room_pr(unlabelled, 42, decision=decision, task=None)  # type: ignore[arg-type]
    assert unlabelled.calls == []

    # A failure is logged, never raised.
    engineer._label_war_room_pr(_GitHub(fail=True), 42, decision=decision, task=_task("p0"))  # type: ignore[arg-type]
