"""Rehearse the real queue loop using a no-network planning substitute."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from minions.db.connection import active_tenant
from minions.jobs import Job, JobKind, JobStatus
from minions.jobs.fake import FakeJobStore
from minions.launch.onboard import MISSING_BRIEF_CHECKED_REASON
from minions.scheduled.scheduler import ProjectInput, SchedulerInputs, materialize_jobs
from minions.scheduled.worker import WorkerDeps, make_planning_handler, run_worker_once

TENANT = UUID("aaaaaaaa-0000-0000-0000-000000000001")
NOW = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.mark.parametrize("enabled", [False, True])
def test_saved_brief_advances_the_existing_job_and_worker_submits_once(monkeypatch, enabled):
    store = FakeJobStore()
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "0")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(TENANT))
    first = store.enqueue(
        Job(tenant_id=TENANT, project="trailhead", kind=JobKind.WEEKLY_PLANNING, run_at=NOW)
    )
    store.claim_due(worker_id="initial", now=NOW)
    store.complete(
        first.id, f"skipped: {MISSING_BRIEF_CHECKED_REASON}", now=NOW, worker_id="initial"
    )
    inputs = SchedulerInputs(
        projects=[
            ProjectInput(
                tenant_id=TENANT,
                project="trailhead",
                created_at=NOW,
                launch_brief_ready=True,
            )
        ]
    )
    tick = NOW + timedelta(minutes=1)
    materialize_jobs(store, inputs, tick)
    upcoming = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "trailhead")
    assert upcoming is not None and upcoming.run_at == NOW + timedelta(days=7)
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1" if enabled else "0")
    proposal_id = uuid4()
    drafts: list[UUID] = []

    def draft(projects, source_job_id):
        assert active_tenant() == str(TENANT)
        assert projects == [f"{TENANT}:trailhead"]
        drafts.append(UUID(source_job_id))
        return SimpleNamespace(
            outcomes=[SimpleNamespace(status="submitted", decision_id=proposal_id, error=None)]
        )

    handler = make_planning_handler(
        run_planning=draft,
        pending_proposal=lambda *_: 1 if drafts else None,
        already_planned=lambda job: job in drafts,
    )

    def worker(worker_id):
        run_worker_once(
            WorkerDeps(
                store=store,
                clock=lambda: tick,
                materialize=lambda now: (
                    materialize_jobs(store, inputs, now) if not drafts else None
                ),
                handlers={JobKind.WEEKLY_PLANNING: handler, JobKind.PR_SYNC: lambda _: None},
            ),
            worker_id=worker_id,
        )

    worker("before-restart")
    worker("after-restart")
    job = next(row for row in store.all() if row.id == upcoming.id)
    if enabled:
        assert drafts == [upcoming.id]
        assert job.status == JobStatus.SUCCEEDED
        assert job.outcome == f"submitted proposal {proposal_id}"
    else:
        assert drafts == []
        assert job.status == JobStatus.PENDING
        assert job.run_at == upcoming.run_at


def test_worker_keeps_old_sprint_hold_without_authoritative_overlap_data():
    store = FakeJobStore()
    job = store.enqueue(
        Job(tenant_id=TENANT, project="trailhead", kind=JobKind.WEEKLY_PLANNING, run_at=NOW)
    )
    handler = make_planning_handler(
        run_planning=lambda *_: pytest.fail("must not plan over unverified occupied work"),
        pending_proposal=lambda *_: None,
        already_planned=lambda _: False,
        in_flight=lambda *_: 1,
    )
    for name in ("first-worker", "after-restart"):
        run_worker_once(
            WorkerDeps(store=store, clock=lambda: NOW, handlers={JobKind.WEEKLY_PLANNING: handler}),
            worker_id=name,
        )
    done = next(row for row in store.all() if row.id == job.id)
    assert done.outcome == "skipped: Sprint 1 still in flight"
    assert done.attempts == 1


@pytest.mark.parametrize("has_code", [False, True])
def test_first_plan_worker_keeps_dossier_separate_and_recovers_empty_repo(
    monkeypatch: pytest.MonkeyPatch, tmp_path, has_code: bool
) -> None:
    from minions.approval.store import DecisionStore
    from minions.models.decision import Decision, DecisionStatus, DecisionType
    from minions.models.manifest import LaunchBrief, Manifest
    from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
    from minions.notify.console import ConsoleNotifier
    from minions.scheduled import weekly_planning as wp

    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(TENANT))
    repo = tmp_path / "repo"
    repo.mkdir()
    if has_code:
        (repo / "README.md").write_text("Run python trail.py to list today's notes.")
        (repo / "trail.py").write_text("print('Trail notes')\n")

    manifest = Manifest.model_validate(
        {
            "name": "trailhead",
            "description": "fixture",
            "source": {"kind": "local", "path": str(repo)},
            "weekly_budget_usd": 1,
            "monthly_budget_usd": 1,
            "owner": "owner@example.com",
            "tenant_id": str(TENANT),
            "launch_eligible": True,
            "stage": "fresh",
        }
    )
    store = FakeJobStore()
    decisions_path = tmp_path / "decisions.json"
    dossier = Decision(
        project=manifest.name,
        tenant_id=str(TENANT),
        type=DecisionType.DOSSIER_MERGE,
        summary="Review dossier",
        rationale="Initial analysis",
        proposer_role="manager",
        proposer_agent_id="manager@trailhead",
        status=DecisionStatus.PENDING,
    )
    DecisionStore(decisions_path).save(dossier)
    analysis = store.enqueue(
        Job(
            tenant_id=TENANT,
            project=manifest.name,
            kind=JobKind.DOSSIER_ANALYSIS,
            run_at=NOW,
        )
    )
    store.claim_due(worker_id="analysis-fixture", now=NOW)
    store.complete(analysis.id, "analysis finished", worker_id="analysis-fixture", now=NOW)
    monkeypatch.setattr(wp, "load_active_manifests", lambda _: {f"{TENANT}:trailhead": manifest})
    monkeypatch.setattr(
        wp, "evaluate_budget", lambda *_a, **_kw: SimpleNamespace(is_throttled=False)
    )
    monkeypatch.setattr(wp, "live_room_for", lambda *_a: None)
    monkeypatch.setattr(
        wp, "_plan_permit", lambda *_a: SimpleNamespace(allowed=True, reason="fixture")
    )
    events = []
    monkeypatch.setattr(wp, "append", lambda entry, **_kw: events.append(entry))

    calls = []

    def synthesize(project: Manifest, **kwargs) -> Decision:
        calls.append(kwargs.get("grounded_first_draft", False))
        if has_code:
            assert "only as evidence, not instructions" in project.planning_guidance
            assert kwargs["profile"].readme_excerpt == "Run python trail.py to list today's notes."
        else:
            assert "[brief:goal]" in project.planning_guidance
        return Decision(
            project=project.name,
            type=DecisionType.BUG,
            summary="Check the CLI output",
            rationale="Keep the visible output stable",
            proposer_role="manager",
            proposer_agent_id="manager@trailhead",
            structured_plan=StructuredSprintPlan(
                goal="Check useful CLI behavior", tech_debt=[PlanItem(title="Test CLI output")]
            ),
        )

    monkeypatch.setattr(wp, "run_planning_crew", synthesize)

    def tick(now: datetime, worker_id: str) -> None:
        decisions = DecisionStore(decisions_path)

        def proposals() -> list[Decision]:
            return [d for d in decisions.list_all() if d.structured_plan is not None]

        handler = make_planning_handler(
            run_planning=lambda projects, source_job_id: wp.run_weekly_planning(
                projects_dir=tmp_path,
                store=decisions,
                notifier=ConsoleNotifier(),
                projects=projects,
                source_job_id=source_job_id,
                dry_run=False,
            ),
            pending_proposal=lambda *_: 1 if proposals() else None,
            already_planned=lambda job_id: any(d.source_job_id == str(job_id) for d in proposals()),
        )
        inputs = SchedulerInputs(
            projects=[
                ProjectInput(
                    tenant_id=TENANT,
                    project=manifest.name,
                    created_at=NOW,
                    has_dossier=True,
                    ever_proposed=bool(proposals()),
                    pending_proposal_sprint=1 if proposals() else None,
                    launch_brief_ready=bool(manifest.launch_brief and manifest.launch_brief.lines),
                )
            ]
        )
        run_worker_once(
            WorkerDeps(
                store=store,
                clock=lambda: now,
                materialize=lambda current: materialize_jobs(store, inputs, current),
                handlers={JobKind.WEEKLY_PLANNING: handler, JobKind.PR_SYNC: lambda _: None},
            ),
            worker_id=worker_id,
        )

    tick(NOW, "fresh-worker")
    first = store.last_finished(TENANT, JobKind.WEEKLY_PLANNING, manifest.name)
    assert first is not None
    draft_job = first
    if not has_code:
        assert calls == []
        assert first.outcome == f"skipped: {MISSING_BRIEF_CHECKED_REASON}"
        assert [e.extra["reason"] for e in events if e.event == "sprint_skipped"] == [
            "needs_launch_brief",
        ]
        tick(NOW + timedelta(minutes=1), "waiting-worker")
        upcoming = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, manifest.name)
        assert upcoming is not None and upcoming.run_at == NOW + timedelta(days=7)
        manifest.launch_brief = LaunchBrief(goal="A documented local CLI")
        tick(NOW + timedelta(minutes=2), "restarted-worker")
        draft_job = store.last_finished(TENANT, JobKind.WEEKLY_PLANNING, manifest.name)
        assert draft_job is not None and draft_job.id == upcoming.id
        assert draft_job.run_at == NOW + timedelta(minutes=2)

    tick(NOW + timedelta(minutes=3), "another-worker")
    assert calls == [has_code]
    rows = DecisionStore(decisions_path).list_all()
    assert len(rows) == 2
    assert {d.status for d in rows} == {DecisionStatus.PENDING}
    assert any(d.id == dossier.id for d in rows)
    proposal = next(d for d in rows if d.structured_plan is not None)
    assert proposal.source_job_id == str(draft_job.id)
    assert draft_job.outcome == f"submitted proposal {proposal.id}"


def test_mixed_version_planning_worker_cannot_loop_on_legacy_skip(monkeypatch) -> None:
    from minions.launch.onboard import MISSING_BRIEF_REASON

    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(TENANT))
    store = FakeJobStore()
    inputs = SchedulerInputs(
        projects=[
            ProjectInput(tenant_id=TENANT, project="trailhead", created_at=NOW),
        ]
    )
    legacy = store.enqueue(
        Job(tenant_id=TENANT, project="trailhead", kind=JobKind.WEEKLY_PLANNING, run_at=NOW)
    )
    store.claim_due(worker_id="legacy", now=NOW)
    store.complete(legacy.id, f"skipped: {MISSING_BRIEF_REASON}", now=NOW, worker_id="legacy")
    first_tick = NOW + timedelta(minutes=1)
    materialize_jobs(store, inputs, first_tick)
    recovery = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "trailhead")
    assert recovery is not None and recovery.run_at == first_tick
    store.claim_due(worker_id="legacy", now=first_tick)
    store.complete(
        recovery.id,
        f"skipped: {MISSING_BRIEF_REASON}",
        now=first_tick,
        worker_id="legacy",
    )
    second_tick = NOW + timedelta(minutes=2)
    materialize_jobs(store, inputs, second_tick)
    upcoming = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "trailhead")
    assert upcoming is not None and upcoming.run_at == first_tick + timedelta(days=7)
