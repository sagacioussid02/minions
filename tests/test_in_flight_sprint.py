"""Issue #229: planning re-proposed a sprint that was approved and still
executing. Sprint 7 repeated Sprint 6's items while Sprint 6's PR #3 was
open.

Three layers, each tested here:
* the scheduler queues no planning while an approved sprint is in flight;
* the worker's pre-check skips a planning job that's already queued;
* the planner is told the items of recent approved sprints and asked not to
  re-propose them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from minions.approval.store import DecisionStore
from minions.crews import planning
from minions.crews.planning import PriorSprint, _sprint_context_block, run_planning_crew
from minions.jobs import Job, JobKind
from minions.jobs.fake import FakeJobStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.scheduled.scheduler import ProjectInput, SchedulerInputs, materialize_jobs
from minions.scheduled.weekly_planning import recent_approved_sprints
from minions.scheduled.worker import make_planning_handler

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def _active_planning(store: FakeJobStore) -> list[Job]:
    return [j for j in store.all() if j.kind == JobKind.WEEKLY_PLANNING and j.is_active]


# ---- scheduler ----------------------------------------------------------------------


def test_no_planning_is_queued_while_a_sprint_is_in_flight() -> None:
    store = FakeJobStore()
    report = materialize_jobs(
        store,
        SchedulerInputs(
            projects=[
                ProjectInput(
                    tenant_id=A,
                    project="p",
                    created_at=NOW - timedelta(days=3),
                    planning_cadence_hours=1,
                    in_flight_sprint=6,
                )
            ]
        ),
        NOW,
    )
    assert _active_planning(store) == []
    blocked = [o for o in report.outcomes if o.action == "blocked"]
    assert blocked[0].reason == "waiting on Sprint 6 to finish (in flight)"
    # Scrum keeps its cadence.
    assert any(j.kind == JobKind.SCRUM for j in store.all())


def test_a_pending_proposal_is_reported_before_an_in_flight_sprint() -> None:
    store = FakeJobStore()
    report = materialize_jobs(
        store,
        SchedulerInputs(
            projects=[
                ProjectInput(
                    tenant_id=A,
                    project="p",
                    created_at=NOW,
                    pending_proposal_sprint=7,
                    in_flight_sprint=6,
                )
            ]
        ),
        NOW,
    )
    assert report.outcomes[0].reason == "waiting on approval of Sprint 7"


def test_planning_resumes_once_the_sprint_finishes() -> None:
    store = FakeJobStore()
    approved = NOW - timedelta(hours=5)
    materialize_jobs(
        store,
        SchedulerInputs(
            projects=[
                ProjectInput(
                    tenant_id=A,
                    project="p",
                    created_at=NOW - timedelta(days=3),
                    planning_cadence_hours=1,
                    last_proposal_resolved_at=approved,
                )
            ]
        ),
        NOW,
    )
    (job,) = _active_planning(store)
    assert job.run_at == NOW  # overdue, so due as soon as nothing is in flight


# ---- worker pre-check -------------------------------------------------------------


def test_the_worker_skips_a_queued_planning_job_while_a_sprint_is_in_flight() -> None:
    calls: list[Any] = []
    handler = make_planning_handler(
        run_planning=lambda projects, job_id: calls.append(projects),
        pending_proposal=lambda t, p: None,
        already_planned=lambda job_id: False,
        in_flight=lambda t, p: 6,
    )
    job = Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=NOW)
    assert handler(job) == "skipped: Sprint 6 still in flight"
    assert calls == []


# ---- planner context ----------------------------------------------------------------


def test_the_planner_is_told_not_to_repropose_recent_sprints() -> None:
    block = _sprint_context_block(
        7,
        today=NOW.date(),
        recent_sprints=[(6, ["Add CONTRIBUTING.md", "Enable baseline CI"])],
    )
    assert "Do not propose again work that shipped or is in progress" in block
    assert "- Sprint 6: Add CONTRIBUTING.md; Enable baseline CI" in block
    assert "Sprint 7" in block


def test_recent_sprints_reach_every_planning_prompt(monkeypatch: Any) -> None:
    from pathlib import Path

    from minions.models.manifest import load_manifest

    manifest = load_manifest(Path(__file__).resolve().parents[1] / "projects" / "demo.yaml")
    seen: dict[str, Any] = {}

    def debate(**kw: Any) -> str:
        seen["debate"] = kw["recent_sprints"]
        raise RuntimeError("debate failed")

    def legacy(**kw: Any) -> str:
        seen["legacy"] = kw["recent_sprints"]
        return '{"goal":"g"}'

    def retry(**kw: Any) -> str:
        seen["retry"] = kw["recent_sprints"]
        return '{"goal":"g","docs":[{"title":"Guide"}]}'

    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", debate)
    monkeypatch.setattr(planning, "_run_legacy_planning_pipeline", legacy)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", retry)
    recent = [(6, ["Add CONTRIBUTING.md"])]
    run_planning_crew(manifest, dry_run=False, api_key="k", sprint_number=7, recent_sprints=recent)
    assert seen == {"debate": recent, "legacy": recent, "retry": recent}


def _manifest(tenant: str | None = str(A)) -> Manifest:
    return Manifest.model_validate(
        {
            "name": "demo-site",
            "description": "d",
            "source": {"kind": "github", "repo": "o/r", "default_branch": "main"},
            "weekly_budget_usd": 25,
            "monthly_budget_usd": 100,
            "owner": "o@o",
            "tenant_id": tenant,
        }
    )


def _sprint(n: int, status: DecisionStatus, titles: list[str], **kw: Any) -> Decision:
    return Decision(
        project=kw.get("project", "demo-site"),
        type=DecisionType.FEATURE,
        summary=f"Sprint {n} proposal",
        rationale="r",
        diff_or_plan="p",
        risk="low",
        proposer_role="manager",
        proposer_agent_id="manager@demo-site",
        sprint_number=n,
        status=status,
        tenant_id=kw.get("tenant", str(A)),
        structured_plan=StructuredSprintPlan(
            goal="g", features=[PlanItem(title=t) for t in titles]
        ),
    )


def test_recent_approved_sprints_lists_only_this_projects_approved_work(tmp_path: Any) -> None:
    store = DecisionStore(tmp_path / "d.json")
    store.save(_sprint(6, DecisionStatus.EXECUTED, ["Add CONTRIBUTING.md", "Enable CI"]))
    store.save(_sprint(5, DecisionStatus.APPROVED, ["Write README"]))
    store.save(_sprint(4, DecisionStatus.REJECTED, ["Rejected idea"]))
    store.save(_sprint(7, DecisionStatus.PENDING, ["Duplicate"]))
    store.save(_sprint(9, DecisionStatus.EXECUTED, ["Other project"], project="other"))
    store.save(_sprint(8, DecisionStatus.EXECUTED, ["Other tenant"], tenant="t2"))
    store.save(_sprint(3, DecisionStatus.EXECUTED, ["Old"]))
    store.save(_sprint(2, DecisionStatus.EXECUTED, ["Older"]))

    # No engineer runs recorded: approved, not built yet (#328).
    assert recent_approved_sprints(store, _manifest()) == [
        PriorSprint(6, ["Add CONTRIBUTING.md", "Enable CI"], "not_started"),
        PriorSprint(5, ["Write README"], "not_started"),
        PriorSprint(3, ["Old"], "not_started"),
    ]


def test_pilot_flag_does_not_disable_overlap_guard_without_reserved_scope(
    monkeypatch: Any,
) -> None:
    """A pilot flag is not proof of independent work or available capacity."""
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(A))
    inputs = SchedulerInputs(
        projects=[
            ProjectInput(
                tenant_id=A,
                project="p",
                created_at=NOW - timedelta(days=3),
                planning_cadence_hours=1,
                in_flight_sprint=6,
            )
        ]
    )
    store = FakeJobStore()
    stale_queued = store.enqueue(
        Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=NOW)
    )

    def unexpected_run(*_args: Any) -> None:
        raise AssertionError("must not invoke the planner with unproved overlap scope")

    for now in (NOW, NOW + timedelta(hours=1)):
        # Rebuild dependencies with the same persistent state, as a restarted
        # scheduler/worker would. The old slot cannot become a second proposal.
        report = materialize_jobs(store, inputs, now)
        assert [job.id for job in _active_planning(store)] == [stale_queued.id]
        assert report.outcomes[0].reason == "waiting on Sprint 6 to finish (in flight)"
        handler = make_planning_handler(
            run_planning=unexpected_run,
            pending_proposal=lambda t, p: None,
            already_planned=lambda job_id: False,
            in_flight=lambda t, p: 6,
        )
        assert handler(stale_queued) == "skipped: Sprint 6 still in flight"
