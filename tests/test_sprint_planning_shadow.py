"""R8 shadow wiring tests: planning-path transitions mirrored into
SprintLifecycle, with a structured shadow-comparison record.

The legacy path (sprint_counters + decisions) must behave exactly as
before with the wiring present; the shadow only observes and compares.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest
from minions.sprints.lifecycle import InMemorySprintStore
from minions.sprints.planning_shadow import record_planning_shadow

TID = "11111111-1111-1111-1111-111111111111"


def _manifest(**kw: Any) -> Manifest:
    base: dict[str, Any] = {
        "name": "alpha",
        "description": "d",
        "owner": "o@example.com",
        "source": {"kind": "local", "path": "/tmp/alpha"},
        "weekly_budget_usd": 10,
        "monthly_budget_usd": 40,
        "tenant_id": TID,
    }
    base.update(kw)
    return Manifest(**base)


def _decision(**kw: Any) -> Decision:
    base: dict[str, Any] = {
        "project": "alpha",
        "type": DecisionType.FEATURE,
        "summary": "Plan the thing",
        "rationale": "test",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@alpha",
        "tenant_id": TID,
    }
    base.update(kw)
    return Decision(**base)


class _FakeDecisionStore:
    def __init__(self, decisions: list[Decision]) -> None:
        self._by_id = {d.id: d for d in decisions}

    def list_all(self) -> list[Decision]:
        return list(self._by_id.values())

    def get(self, decision_id: Any) -> Decision | None:
        return self._by_id.get(decision_id)


def test_shadow_mirrors_draft_and_emits_comparison() -> None:
    decision = _decision(status=DecisionStatus.PENDING, sprint_number=0)
    store = InMemorySprintStore()
    record = record_planning_shadow(
        sprint_store=store,
        decision_store=_FakeDecisionStore([decision]),
        manifest=_manifest(),
        decision=decision,
    )
    assert record.shadow_created is True
    assert record.shadow_state == "pending"
    assert record.transition == "T1"
    # The lifecycle sprint exists and is the only sprint in the store.
    sprints = store.list_for_project(TID, "alpha")
    assert len(sprints) == 1
    assert sprints[0].decision_id == str(decision.id)
    assert sprints[0].payload["shadow"] is True
    # The record is structured and JSON-round-trippable for the feed.
    assert json.loads(json.dumps(record.to_dict()))["decision_id"] == str(decision.id)
    assert record.legacy["headline_number"] == 0
    assert record.canonical["headline_number"] == record.shadow_display_number


def test_shadow_is_idempotent_per_decision() -> None:
    decision = _decision(status=DecisionStatus.PENDING, sprint_number=2)
    store = InMemorySprintStore()
    fake = _FakeDecisionStore([decision])
    first = record_planning_shadow(
        sprint_store=store, decision_store=fake, manifest=_manifest(), decision=decision
    )
    second = record_planning_shadow(
        sprint_store=store, decision_store=fake, manifest=_manifest(), decision=decision
    )
    assert first.shadow_created is True
    assert second.shadow_created is False
    assert second.transition == "replay"
    assert len(store.list_for_project(TID, "alpha")) == 1


def test_shadow_advances_when_planning_auto_approved() -> None:
    decision = _decision(status=DecisionStatus.APPROVED, sprint_number=1)
    store = InMemorySprintStore()
    record = record_planning_shadow(
        sprint_store=store,
        decision_store=_FakeDecisionStore([decision]),
        manifest=_manifest(),
        decision=decision,
    )
    assert record.shadow_state == "approved_not_dispatched"
    transitions = store.list_transitions(store.list_for_project(TID, "alpha")[0].sprint_id)
    assert [t.transition for t in transitions] == ["T1", "T3"]


def test_forced_divergence_produces_a_flagged_record() -> None:
    """Legacy says this is Sprint 7; the unseeded shadow sequence can
    only call it Sprint 1. The comparison record must flag that —
    classified as the expected unseeded-sequence gap, never hidden."""
    decision = _decision(status=DecisionStatus.PENDING, sprint_number=7)
    record = record_planning_shadow(
        sprint_store=InMemorySprintStore(),
        decision_store=_FakeDecisionStore([decision]),
        manifest=_manifest(),
        decision=decision,
    )
    assert record.shadow_display_number == 1
    assert record.legacy_sprint_number == 7
    flagged = {(d["kind"], d["field"]) for d in record.divergences}
    assert ("expected-fix", "shadow_display_number") in flagged


def test_legacy_duplicate_numbers_surface_as_data_defect() -> None:
    keeper = _decision(status=DecisionStatus.EXECUTED, sprint_number=3)
    duplicate = _decision(status=DecisionStatus.PENDING, sprint_number=3)
    record = record_planning_shadow(
        sprint_store=InMemorySprintStore(),
        decision_store=_FakeDecisionStore([keeper, duplicate]),
        manifest=_manifest(),
        decision=keeper,
    )
    flagged = {(d["kind"], d["field"]) for d in record.divergences}
    assert ("legacy-data-defect", "display_number") in flagged


# ---- live planning path: legacy behavior unchanged, record emitted ----------


class _RecordingNotifier:
    def __init__(self) -> None:
        self.approval_requests: list[Decision] = []

    def notify_approval_request(self, decision: Decision) -> None:
        self.approval_requests.append(decision)

    def notify_decision_resolved(self, decision: Decision) -> None:
        pass

    def notify_text(self, *, subject: str, body: str) -> None:
        pass


def test_weekly_planning_shadow_wiring_keeps_legacy_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.approval.store import DecisionStore
    from minions.scheduled import run_weekly_planning
    from minions.scheduled import weekly_planning as wp
    from minions.sprints.store import SprintCounterStore

    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    src = tmp_path / "alpha"
    src.mkdir()
    (src / "README.md").write_text("# alpha")
    (projects_dir / "alpha.yaml").write_text(
        "name: alpha\ndescription: test fixture\nsource:\n  kind: local\n"
        f"  path: {src}\n  default_branch: main\nweekly_budget_usd: 1.0\n"
        "monthly_budget_usd: 4.0\nowner: t@t\n"
    )
    # Outer run is live (shadow guard requires it); the crew itself is
    # forced dry, the pattern the run-records tests use.
    real = wp.run_planning_crew
    monkeypatch.setattr(wp, "run_planning_crew", lambda m, **kw: real(m, **{**kw, "dry_run": True}))

    store = DecisionStore(tmp_path / "decisions.json")
    notifier = _RecordingNotifier()
    lifecycle_store = InMemorySprintStore()
    sprints_path = tmp_path / "sprints.json"
    log = tmp_path / "activity.jsonl"
    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=store,
        notifier=notifier,
        dry_run=False,
        projects=["alpha"],
        sprints_path=sprints_path,
        sprint_lifecycle_store=lifecycle_store,
        activity_log_path=log,
    )

    # Legacy behavior is exactly as before the wiring existed.
    assert report.submitted == 1
    assert report.errored == 0
    [decision] = store.list_all()
    assert decision.sprint_number == 0  # legacy counter: first bump is Sprint 0
    assert SprintCounterStore(sprints_path).current("alpha") == 0
    assert len(notifier.approval_requests) == 1
    assert decision.status == DecisionStatus.PENDING

    # The shadow mirrored the transition and emitted its record.
    shadow = lifecycle_store.list_for_project(decision.tenant_id, "alpha")
    assert len(shadow) == 1
    assert shadow[0].state == "pending"
    assert shadow[0].decision_id == str(decision.id)
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    [entry] = [e for e in rows if e["event"] == "sprint_shadow_compared"]
    assert entry["decision_id"] == str(decision.id)
    assert entry["legacy_sprint_number"] == 0
    assert entry["shadow_display_number"] == shadow[0].display_number
    flagged = {(d["kind"], d["field"]) for d in entry["divergences"]}
    assert ("expected-fix", "shadow_display_number") in flagged
