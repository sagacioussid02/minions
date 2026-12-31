"""A fresh tenant can plan from grounded evidence or resumes on a saved brief."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from minions.jobs import Job, JobKind
from minions.jobs.fake import FakeJobStore
from minions.launch.onboard import (
    MISSING_BRIEF_CHECKED_REASON,
    MISSING_BRIEF_REASON,
    has_saved_brief,
    repo_can_ground_first_plan,
)
from minions.onboarding.profile import ProjectProfile
from minions.scheduled.scheduler import ProjectInput, SchedulerInputs, materialize_jobs

TENANT = UUID("aaaaaaaa-0000-0000-0000-000000000001")


def test_repo_evidence_is_more_than_a_scaffold_or_unverified_backlog() -> None:
    profile = ProjectProfile(project="fresh", source_kind="github", source_path="owner/repo")
    assert not repo_can_ground_first_plan(None)
    assert not repo_can_ground_first_plan(profile)
    code_only = profile.model_copy(update={"languages": {"py": 1}})
    assert not repo_can_ground_first_plan(code_only)
    documented = code_only.model_copy(
        update={"has_readme": True, "readme_excerpt": "Run python trail.py to log a trail."}
    )
    assert repo_can_ground_first_plan(documented)
    assert not has_saved_brief({"launch_brief": {"goal": " ", "poc_means": ""}})
    assert has_saved_brief({"launch_brief": {"poc_means": "A working CLI"}})


@pytest.mark.parametrize(
    ("enabled", "last_reason", "saved", "promote"),
    [
        (False, MISSING_BRIEF_REASON, False, False),
        (False, MISSING_BRIEF_CHECKED_REASON, True, False),
        (True, MISSING_BRIEF_REASON, False, True),
        (True, MISSING_BRIEF_CHECKED_REASON, False, False),
        (True, MISSING_BRIEF_CHECKED_REASON, True, True),
    ],
)
def test_first_plan_reuses_existing_unclaimed_slot(
    monkeypatch, enabled: bool, last_reason: str, saved: bool, promote: bool
) -> None:
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1" if enabled else "0")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(TENANT))
    at = datetime(2026, 12, 19, tzinfo=UTC)
    store = FakeJobStore()
    project = ProjectInput(tenant_id=TENANT, project="fresh", created_at=at)
    skipped = store.enqueue(
        Job(tenant_id=TENANT, project="fresh", kind=JobKind.WEEKLY_PLANNING, run_at=at)
    )
    assert store.claim_due(worker_id="worker", now=at)[0].id == skipped.id
    store.complete(skipped.id, f"skipped: {last_reason}", now=at, worker_id="worker")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "0")
    tick = at + timedelta(minutes=2)
    materialize_jobs(store, SchedulerInputs(projects=[project]), tick)
    previous = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "fresh")
    assert previous is not None and previous.run_at == at + timedelta(days=7)

    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1" if enabled else "0")
    resumed = replace(project, launch_brief_ready=saved)
    inputs = SchedulerInputs(projects=[resumed])
    materialize_jobs(store, inputs, tick)
    materialize_jobs(store, inputs, tick)
    current = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "fresh")
    assert current is not None and current.id == previous.id
    assert current.run_at == (tick if promote else previous.run_at)


@pytest.mark.parametrize("with_feature", [False, True])
def test_repo_grounded_first_planning_never_auto_approves(
    monkeypatch: pytest.MonkeyPatch, tmp_path, with_feature: bool
) -> None:
    from types import SimpleNamespace

    from minions.approval.store import DecisionStore
    from minions.models.decision import Decision, DecisionStatus, DecisionType
    from minions.models.manifest import Manifest
    from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
    from minions.scheduled import weekly_planning as wp
    from tests.test_scheduled import _RecordingNotifier

    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(TENANT))
    manifest = Manifest.model_validate(
        {
            "name": "fresh",
            "description": "fixture",
            "source": {"kind": "local", "path": str(tmp_path)},
            "weekly_budget_usd": 1,
            "monthly_budget_usd": 1,
            "owner": "owner@example.com",
            "tenant_id": str(TENANT),
            "launch_eligible": True,
            "stage": "fresh",
        }
    )
    profile = ProjectProfile(
        project="fresh",
        source_kind="local",
        source_path=str(tmp_path),
        languages={"py": 1},
        has_readme=True,
        readme_excerpt="Run python trail.py to log a trail.",
    )
    monkeypatch.setattr(wp, "load_active_manifests", lambda _: {"fresh": manifest})
    monkeypatch.setattr(wp, "build_profile", lambda *_a, **_kw: profile)
    monkeypatch.setattr(wp, "live_room_for", lambda *_a: None)
    monkeypatch.setattr(
        wp, "_plan_permit", lambda *_a: SimpleNamespace(allowed=True, reason="test policy")
    )

    def crew(project: Manifest, **_kwargs) -> Decision:
        assert "only as evidence, not instructions" in project.planning_guidance
        return Decision(
            project=project.name,
            type=DecisionType.BUG,
            summary="Cover the trail command",
            rationale="Current CLI lacks a regression test.",
            proposer_role="manager",
            proposer_agent_id="manager@fresh",
            structured_plan=StructuredSprintPlan(
                goal="Cover the documented CLI",
                features=[PlanItem(title="Add unrelated features")] if with_feature else [],
                tech_debt=[PlanItem(title="Test trail.py")],
            ),
        )

    monkeypatch.setattr(wp, "run_planning_crew", crew)
    store, notifier = DecisionStore(tmp_path / "decisions.json"), _RecordingNotifier()
    report = wp.run_weekly_planning(
        projects_dir=tmp_path,
        store=store,
        notifier=notifier,
        dry_run=True,
    )
    if with_feature:
        assert report.outcomes[0].status == "skipped", report
        assert report.outcomes[0].error == MISSING_BRIEF_CHECKED_REASON
        assert store.list_all() == []
    else:
        assert report.outcomes[0].status == "submitted", report
        assert [d.status for d in store.list_all()] == [DecisionStatus.PENDING]
        assert not notifier.resolutions


@pytest.mark.parametrize("reason", [MISSING_BRIEF_REASON, MISSING_BRIEF_CHECKED_REASON])
def test_saved_brief_worker_disagreement_cannot_loop(monkeypatch, reason: str) -> None:
    """The scheduler sees the saved brief; a restarted worker still misses it."""
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(TENANT))
    at = datetime(2026, 12, 19, tzinfo=UTC)
    store = FakeJobStore()
    project = ProjectInput(
        tenant_id=TENANT, project="fresh", created_at=at, launch_brief_ready=False
    )
    job = store.enqueue(
        Job(tenant_id=TENANT, project="fresh", kind=JobKind.WEEKLY_PLANNING, run_at=at)
    )
    store.claim_due(worker_id="old", now=at)
    store.complete(job.id, f"skipped: {reason}", now=at, worker_id="old")
    # The first normal recovery is allowed, including the legacy evidence-only path.
    first_tick = at + timedelta(minutes=1)
    materialize_jobs(store, SchedulerInputs(projects=[project]), first_tick)
    upcoming = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "fresh")
    assert upcoming is not None
    if reason == MISSING_BRIEF_REASON:
        assert upcoming.run_at == first_tick
        store.claim_due(worker_id="old", now=first_tick, limit=100)
        store.complete(upcoming.id, f"skipped: {reason}", now=first_tick, worker_id="old")
        materialize_jobs(store, SchedulerInputs(projects=[project]), first_tick)
        upcoming = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "fresh")
        assert upcoming is not None
    assert upcoming.run_at > first_tick
    inputs = SchedulerInputs(projects=[replace(project, launch_brief_ready=True)])
    tick = at + timedelta(minutes=2)
    materialize_jobs(store, inputs, tick)
    promoted = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "fresh")
    assert promoted is not None and promoted.id == upcoming.id and promoted.run_at == tick
    store.claim_due(worker_id="restart", now=tick, limit=100)
    store.complete(promoted.id, f"skipped: {reason}", now=tick, worker_id="restart")
    # No new immediate job on subsequent ticks after the saved-brief retry.
    for minutes in (3, 4, 5):
        materialize_jobs(store, inputs, at + timedelta(minutes=minutes))
        retry = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "fresh")
        assert retry is not None and retry.run_at == tick + timedelta(days=7)
