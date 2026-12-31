"""Scheduler scenarios (epic #212, WS2). See the "One scheduler owns
recurrence", "No planning over a pending proposal", "Onboarding through the
queue" and "Safety-net sweeps" requirements in
openspec/changes/tenant-control-plane/specs/control-plane/spec.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from minions.jobs import Job, JobKind, JobStatus, ritual_key
from minions.jobs.fake import FakeJobStore
from minions.models.manifest import Manifest
from minions.scheduled.scheduler import (
    ANALYSIS_WAITING_REASON,
    MIN_PLANNING_CADENCE_HOURS,
    MIN_RITUAL_CADENCE_HOURS,
    SCHEDULER_SOURCE,
    ProjectInput,
    SchedulerInputs,
    TenantInput,
    cadence_hours,
    materialize_jobs,
)

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
B = UUID("bbbbbbbb-0000-0000-0000-000000000002")
CREATED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
H = timedelta(hours=1)


def _project(**overrides: Any) -> ProjectInput:
    base: dict[str, Any] = {"tenant_id": A, "project": "p", "created_at": CREATED}
    base.update(overrides)
    return ProjectInput(**base)


def _inputs(*projects: ProjectInput, tenants: list[TenantInput] | None = None) -> SchedulerInputs:
    return SchedulerInputs(projects=list(projects), tenants=tenants or [])


def _active(store: FakeJobStore, kind: JobKind, project: str | None = "p") -> list[Job]:
    return [j for j in store.all() if j.kind == kind and j.project == project and j.is_active]


def _finish(store: FakeJobStore, kind: JobKind, at: datetime, project: str = "p") -> None:
    """Run the active job of ``kind`` at ``at``, as the worker would."""
    (job,) = _active(store, kind, project)
    store.reschedule(job.id, at)
    claimed = store.claim_due(worker_id="w", now=at, limit=10)
    target = next(j for j in claimed if j.id == job.id)
    for other in claimed:
        if other.id != target.id:
            store.defer(other.id, other.run_at, reason="test")
    store.complete(target.id, now=at)


# ---- manifest fields (C3) --------------------------------------------------


def _manifest(**fields: Any) -> Manifest:
    return Manifest.model_validate(
        {
            "name": "p",
            "description": "d",
            "source": {"kind": "github", "repo": "o/r", "default_branch": "main"},
            "weekly_budget_usd": 25,
            "monthly_budget_usd": 100,
            "owner": "o@o",
            **fields,
        }
    )


def test_cadence_defaults_to_weekly() -> None:
    m = _manifest()
    assert (m.planning_cadence_hours, m.scrum_cadence_hours) == (168, 168)


@pytest.mark.parametrize("hours", [0, 721, -5])
def test_cadence_outside_1h_to_30d_is_rejected(hours: int) -> None:
    with pytest.raises(ValidationError):
        _manifest(planning_cadence_hours=hours)
    with pytest.raises(ValidationError):
        _manifest(scrum_cadence_hours=hours)


@pytest.mark.parametrize("hours", [1, 24, 720])
def test_cadence_bounds_are_inclusive(hours: int) -> None:
    assert _manifest(planning_cadence_hours=hours).planning_cadence_hours == hours


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({}, 168),
        # Planning is work: it follows the manifest cadence down to 1h.
        # Scrum is a ritual: beta design rule 5 keeps its daily floor
        # (minionsy had 1 and ran 168 scrums a week).
        ({"planning_cadence_hours": 1}, 1),
        ({"planning_cadence_hours": 2}, 2),
        ({"scrum_cadence_hours": 1}, 24),
        ({"planning_cadence_hours": 30}, 30),
        ({"planning_cadence_hours": 0}, 168),
        ({"planning_cadence_hours": "abc"}, 168),
        ({"planning_cadence_hours": 9999}, 168),
    ],
)
def test_the_loader_falls_back_on_bad_stored_values(raw: dict[str, Any], expected: int) -> None:
    name = next(iter(raw), "planning_cadence_hours")
    # Mirror the load_scheduler_inputs call sites: planning gets the 1h
    # floor, scrum keeps the ritual floor.
    floor = (
        MIN_PLANNING_CADENCE_HOURS if name == "planning_cadence_hours" else MIN_RITUAL_CADENCE_HOURS
    )
    assert cadence_hours(raw, name, floor=floor) == expected


# ---- recurrence ------------------------------------------------------------


def test_first_occurrence_is_due_one_interval_after_creation() -> None:
    store = FakeJobStore()
    created = NOW - timedelta(hours=2)
    materialize_jobs(store, _inputs(_project(created_at=created)), NOW)

    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == created + timedelta(hours=168)
    assert planning.dedupe_key == ritual_key(A, "p", JobKind.WEEKLY_PLANNING)
    assert planning.payload == {"source": SCHEDULER_SOURCE}
    (scrum,) = _active(store, JobKind.SCRUM)
    assert scrum.run_at == created + timedelta(hours=168)


def _project_from_manifest(
    *, planning: int | None = None, scrum: int | None = None
) -> ProjectInput:
    """A project as load_scheduler_inputs builds it from a stored manifest."""
    raw: dict[str, Any] = {}
    if planning is not None:
        raw["planning_cadence_hours"] = planning
    if scrum is not None:
        raw["scrum_cadence_hours"] = scrum
    return _project(
        planning_cadence_hours=cadence_hours(
            raw, "planning_cadence_hours", floor=MIN_PLANNING_CADENCE_HOURS
        ),
        scrum_cadence_hours=cadence_hours(raw, "scrum_cadence_hours"),
    )


@pytest.mark.parametrize(("manifest_hours", "expected_hours"), [(168, 168), (1, 1), (2, 2)])
def test_next_planning_follows_the_manifest_planning_cadence(
    manifest_hours: int, expected_hours: int
) -> None:
    """Dot's #686 proof: a completed planning job recurs after the manifest
    planning cadence, not after a floored 24h."""
    store = FakeJobStore()
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=NOW))
    _finish(store, JobKind.WEEKLY_PLANNING, NOW)

    materialize_jobs(store, _inputs(_project_from_manifest(planning=manifest_hours)), NOW)

    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == NOW + timedelta(hours=expected_hours)


def test_next_scrum_keeps_the_daily_floor_below_a_daily_manifest_cadence() -> None:
    store = FakeJobStore()
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.SCRUM, run_at=NOW))
    _finish(store, JobKind.SCRUM, NOW)

    materialize_jobs(store, _inputs(_project_from_manifest(scrum=1)), NOW)

    (scrum,) = _active(store, JobKind.SCRUM)
    assert scrum.run_at == NOW + timedelta(hours=24)


def test_hourly_cadence_is_stable_across_repeated_calls() -> None:
    store = FakeJobStore()
    project = _project(planning_cadence_hours=1, scrum_cadence_hours=1)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=NOW))
    _finish(store, JobKind.WEEKLY_PLANNING, NOW)

    for minute in range(0, 60, 5):
        materialize_jobs(store, _inputs(project), NOW + timedelta(minutes=minute))

    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == NOW + H
    assert len(_active(store, JobKind.SCRUM)) == 1


def test_one_planning_job_per_hour_window() -> None:
    store = FakeJobStore()
    project = _project(planning_cadence_hours=1)
    now = NOW
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=now))
    runs = []
    for _ in range(4):
        _finish(store, JobKind.WEEKLY_PLANNING, now)
        runs.append(now)
        materialize_jobs(store, _inputs(project), now + timedelta(minutes=1))
        (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
        now = planning.run_at
    assert [r - runs[0] for r in runs] == [timedelta(0), H, 2 * H, 3 * H]


def test_a_weekly_project_is_not_due_before_its_week_elapses() -> None:
    store = FakeJobStore()
    two_days_ago = NOW - timedelta(days=2)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=two_days_ago))
    _finish(store, JobKind.WEEKLY_PLANNING, two_days_ago)

    materialize_jobs(store, _inputs(_project()), NOW)

    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == two_days_ago + timedelta(days=7)
    claimable = store.claim_due(worker_id="w", now=NOW, limit=10)
    assert all(j.kind != JobKind.WEEKLY_PLANNING for j in claimable)


def test_an_outage_coalesces_into_one_due_job() -> None:
    store = FakeJobStore()
    long_ago = NOW - timedelta(hours=5)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=long_ago))
    _finish(store, JobKind.WEEKLY_PLANNING, long_ago)

    materialize_jobs(store, _inputs(_project(planning_cadence_hours=1)), NOW)

    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == NOW


def test_a_cadence_change_moves_the_pending_job() -> None:
    store = FakeJobStore()
    last = NOW - timedelta(minutes=10)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=last))
    _finish(store, JobKind.WEEKLY_PLANNING, last)
    materialize_jobs(store, _inputs(_project()), NOW)
    assert _active(store, JobKind.WEEKLY_PLANNING)[0].run_at == last + timedelta(days=7)

    report = materialize_jobs(store, _inputs(_project(planning_cadence_hours=1)), NOW)

    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == last + H
    assert report.count("rescheduled") == 1


def test_a_dead_job_does_not_end_the_cadence() -> None:
    store = FakeJobStore()
    died = NOW - timedelta(minutes=30)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.SCRUM, run_at=died, max_attempts=1))
    job = store.claim_due(worker_id="w", now=died)[0]
    store.fail(job.id, "boom", now=died)

    materialize_jobs(store, _inputs(_project(scrum_cadence_hours=1)), NOW)

    (scrum,) = _active(store, JobKind.SCRUM)
    assert scrum.run_at == died + H


# ---- pending proposals (A11) ---------------------------------------------------


def test_no_planning_while_a_proposal_is_pending() -> None:
    store = FakeJobStore()
    report = materialize_jobs(
        store, _inputs(_project(planning_cadence_hours=1, pending_proposal_sprint=2)), NOW
    )
    assert _active(store, JobKind.WEEKLY_PLANNING) == []
    blocked = [o for o in report.outcomes if o.action == "blocked"]
    assert blocked[0].reason == "waiting on approval of Sprint 2"
    # Scrum is not blocked by a pending proposal.
    assert len(_active(store, JobKind.SCRUM)) == 1


def test_after_approval_the_next_planning_is_one_interval_later() -> None:
    store = FakeJobStore()
    planned = NOW - timedelta(hours=5)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=planned))
    _finish(store, JobKind.WEEKLY_PLANNING, planned)
    approved = NOW - timedelta(minutes=10)

    materialize_jobs(
        store,
        _inputs(_project(planning_cadence_hours=1, last_proposal_resolved_at=approved)),
        NOW,
    )

    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == approved + H


# ---- first planning follows analysis, not the dossier decision (#541) -------


def test_first_planning_waits_on_active_initial_analysis() -> None:
    store = FakeJobStore()
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.DOSSIER_ANALYSIS, run_at=NOW))
    report = materialize_jobs(store, _inputs(_project()), NOW)
    assert _active(store, JobKind.WEEKLY_PLANNING) == []
    assert [o.reason for o in report.outcomes if o.action == "blocked"] == [ANALYSIS_WAITING_REASON]
    assert len(_active(store, JobKind.SCRUM)) == 1


def test_analysis_refresh_does_not_change_established_cadence() -> None:
    store = FakeJobStore()
    planned = NOW - timedelta(minutes=30)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=planned))
    _finish(store, JobKind.WEEKLY_PLANNING, planned)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.DOSSIER_ANALYSIS, run_at=NOW))
    report = materialize_jobs(
        store, _inputs(_project(ever_proposed=True, planning_cadence_hours=1)), NOW
    )
    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == planned + H
    assert not [o for o in report.outcomes if o.action == "blocked"]


def test_first_planning_does_not_bypass_retry_backoff() -> None:
    store = FakeJobStore()
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.DOSSIER_ANALYSIS, run_at=NOW - H))
    _finish(store, JobKind.DOSSIER_ANALYSIS, NOW - H)
    planned = store.enqueue(
        Job(
            tenant_id=A,
            project="p",
            kind=JobKind.WEEKLY_PLANNING,
            run_at=NOW,
            payload={"source": SCHEDULER_SOURCE},
        )
    )
    assert store.claim_due(worker_id="w", now=NOW)[0].id == planned.id
    retry = store.fail(planned.id, "transient provider failure", now=NOW, worker_id="w")
    materialize_jobs(store, _inputs(_project()), NOW)
    (active,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert active.id == retry.id and active.run_at == retry.run_at > NOW


def test_first_planning_no_proposal_uses_cadence_after_attempt() -> None:
    store = FakeJobStore()
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.DOSSIER_ANALYSIS, run_at=NOW - H))
    _finish(store, JobKind.DOSSIER_ANALYSIS, NOW - H)
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=NOW))
    _finish(store, JobKind.WEEKLY_PLANNING, NOW)
    materialize_jobs(store, _inputs(_project()), NOW)
    (active,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert active.run_at == NOW + timedelta(days=7)


# ---- onboarding (A12) ----------------------------------------------------------


def test_onboarding_jobs_are_left_alone_and_nothing_is_added() -> None:
    store = FakeJobStore()
    project = _project(created_at=NOW, planning_cadence_hours=1)
    for kind in (JobKind.WEEKLY_PLANNING, JobKind.SCRUM):
        store.enqueue(
            Job(
                tenant_id=A,
                project="p",
                kind=kind,
                run_at=NOW,
                dedupe_key=ritual_key(A, "p", kind),
                payload={"source": "onboarding"},
            )
        )

    for minute in (0, 5, 10):
        materialize_jobs(store, _inputs(project), NOW + timedelta(minutes=minute))

    jobs = store.all()
    assert len(jobs) == 2
    assert all(j.run_at == NOW and j.payload == {"source": "onboarding"} for j in jobs)


def test_a_due_job_is_not_pushed_back() -> None:
    store = FakeJobStore()
    materialize_jobs(store, _inputs(_project(created_at=NOW - timedelta(days=30))), NOW)
    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == NOW

    materialize_jobs(store, _inputs(_project(created_at=NOW - timedelta(days=30))), NOW + H)
    assert _active(store, JobKind.WEEKLY_PLANNING)[0].run_at == NOW


# ---- safety nets (A13) ---------------------------------------------------------


def test_execute_sweep_appears_only_while_approvals_wait() -> None:
    store = FakeJobStore()
    materialize_jobs(store, _inputs(tenants=[TenantInput(tenant_id=A)]), NOW)
    assert _active(store, JobKind.EXECUTE_APPROVED, None) == []

    materialize_jobs(store, _inputs(tenants=[TenantInput(tenant_id=A, approved_unexecuted=2)]), NOW)
    (sweep,) = _active(store, JobKind.EXECUTE_APPROVED, None)
    assert sweep.run_at == NOW
    assert sweep.dedupe_key == f"{A}:execute_approved:sweep"


def test_execute_sweep_runs_an_hour_after_the_last_execute() -> None:
    store = FakeJobStore()
    ran = NOW - timedelta(minutes=20)
    store.enqueue(Job(tenant_id=A, kind=JobKind.EXECUTE_APPROVED, run_at=ran))
    _finish(store, JobKind.EXECUTE_APPROVED, ran, project=None)  # type: ignore[arg-type]

    materialize_jobs(store, _inputs(tenants=[TenantInput(tenant_id=A, approved_unexecuted=1)]), NOW)

    (sweep,) = _active(store, JobKind.EXECUTE_APPROVED, None)
    assert sweep.run_at == ran + H


def test_an_approval_job_covers_the_sweep() -> None:
    store = FakeJobStore()
    store.enqueue(
        Job(
            tenant_id=A,
            kind=JobKind.EXECUTE_APPROVED,
            run_at=NOW,
            dedupe_key=f"{A}:execute_approved:d1",
        )
    )
    materialize_jobs(store, _inputs(tenants=[TenantInput(tenant_id=A, approved_unexecuted=1)]), NOW)
    assert len(_active(store, JobKind.EXECUTE_APPROVED, None)) == 1


def test_pr_sync_runs_hourly_while_prs_are_unmerged() -> None:
    store = FakeJobStore()
    materialize_jobs(store, _inputs(tenants=[TenantInput(tenant_id=A, unmerged_runs=1)]), NOW)
    (sync,) = _active(store, JobKind.PR_SYNC, None)
    assert sync.run_at == NOW

    _finish(store, JobKind.PR_SYNC, NOW, project=None)  # type: ignore[arg-type]
    materialize_jobs(store, _inputs(tenants=[TenantInput(tenant_id=A, unmerged_runs=1)]), NOW)
    assert _active(store, JobKind.PR_SYNC, None)[0].run_at == NOW + H

    store2 = FakeJobStore()
    materialize_jobs(store2, _inputs(tenants=[TenantInput(tenant_id=B)]), NOW)
    assert store2.all() == []


def test_materialize_is_idempotent_at_one_instant() -> None:
    store = FakeJobStore()
    inputs = _inputs(
        _project(tenant_id=A),
        _project(tenant_id=B, project="q"),
        tenants=[TenantInput(tenant_id=A, approved_unexecuted=1, unmerged_runs=1)],
    )
    materialize_jobs(store, inputs, NOW)
    first = [(j.id, j.run_at, j.status) for j in store.all()]
    report = materialize_jobs(store, inputs, NOW)
    assert [(j.id, j.run_at, j.status) for j in store.all()] == first
    assert report.count("enqueued") == 0
    assert report.count("rescheduled") == 0
    assert {j.status for j in store.all()} == {JobStatus.PENDING}


def test_the_founder_is_never_scheduled() -> None:
    """load_scheduler_inputs excludes the founder; with no input, no jobs."""
    store = FakeJobStore()
    materialize_jobs(store, SchedulerInputs(), NOW)
    assert store.all() == []


def test_pr_review_is_materialized_with_pr_sync_and_never_without_open_prs() -> None:
    store = FakeJobStore()
    materialize_jobs(store, _inputs(tenants=[TenantInput(tenant_id=A, unmerged_runs=1)]), NOW)
    assert len(_active(store, JobKind.PR_REVIEW, None)) == 1
    store2 = FakeJobStore()
    materialize_jobs(store2, _inputs(tenants=[TenantInput(tenant_id=B)]), NOW)
    assert _active(store2, JobKind.PR_REVIEW, None) == []


# ---- #389: a pending proposal gets a periodic re-check ---------------------------


def test_a_pending_proposal_schedules_a_proposal_check() -> None:
    from minions.jobs.fake import FakeJobStore
    from minions.scheduled.scheduler import (
        ProjectInput,
        SchedulerInputs,
        TenantInput,
        materialize_jobs,
    )

    tid = UUID(int=7)
    now = datetime(2026, 12, 17, tzinfo=UTC)

    def kinds(pending: int | None) -> list[str]:
        store = FakeJobStore()
        inputs = SchedulerInputs(
            projects=[
                ProjectInput(
                    tenant_id=tid, project="p", created_at=now, pending_proposal_sprint=pending
                )
            ],
            tenants=[TenantInput(tenant_id=tid)],
        )
        materialize_jobs(store, inputs, now)
        return sorted(j.kind.value for j in store.all())

    assert "proposal_check" in kinds(3)
    assert "proposal_check" not in kinds(None)


# ---- project-direction A2: "what changed" is rewritten after new merges --------


def test_a_merge_newer_than_the_summary_queues_one_rewrite() -> None:
    store = FakeJobStore()
    p = _project(newest_merge_at=NOW - H, summary_through_at=NOW - 5 * H)
    materialize_jobs(store, _inputs(p), NOW)
    materialize_jobs(store, _inputs(p), NOW)  # idempotent: a burst still makes one job
    (job,) = _active(store, JobKind.PROGRESS_SUMMARY)
    assert job.run_at == NOW


def test_no_rewrite_when_the_summary_covers_the_newest_merge_or_nothing_merged() -> None:
    store = FakeJobStore()
    materialize_jobs(
        store, _inputs(_project(newest_merge_at=NOW - H, summary_through_at=NOW - H)), NOW
    )
    materialize_jobs(store, _inputs(_project(project="q")), NOW)
    assert not [j for j in store.all() if j.kind == JobKind.PROGRESS_SUMMARY]


def test_rewrites_are_at_most_every_six_hours() -> None:
    store = FakeJobStore()
    p = _project(newest_merge_at=NOW - H)
    materialize_jobs(store, _inputs(p), NOW)
    _finish(store, JobKind.PROGRESS_SUMMARY, NOW)
    later = NOW + H
    newer = _project(newest_merge_at=later, summary_through_at=NOW - H)
    materialize_jobs(store, _inputs(newer), later)
    (job,) = _active(store, JobKind.PROGRESS_SUMMARY)
    assert job.run_at == NOW + 6 * H
