"""Offline launch clock rehearsal using the real scheduler and a fake queue."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from minions.jobs import Job, JobKind
from minions.jobs.fake import FakeJobStore
from minions.launch.onboard import MISSING_BRIEF_CHECKED_REASON
from minions.scheduled.scheduler import ProjectInput, SchedulerInputs, materialize_jobs

TENANT = UUID("aaaaaaaa-0000-0000-0000-000000000001")


def test_accelerated_launch_scheduler_rehearsal_keeps_approval_and_project_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Advance the scheduler's real clock inputs, not production's cadence."""
    from minions.scheduled.scheduler import launch_counted

    monkeypatch.setenv("MINIONS_LAUNCH", "on")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(TENANT))
    at = datetime(2026, 12, 19, tzinfo=UTC)
    store = FakeJobStore()
    other = UUID("bbbbbbbb-0000-0000-0000-000000000002")
    p = ProjectInput(
        tenant_id=TENANT,
        project="trailhead",
        created_at=at,
        launch_counted=launch_counted({"launch_eligible": True}, None),
    )
    unrelated = ProjectInput(tenant_id=other, project="other", created_at=at)

    def tick(project: ProjectInput, now: datetime) -> Job | None:
        materialize_jobs(store, SchedulerInputs(projects=[project, unrelated]), now)
        return store.next_due(TENANT, JobKind.WEEKLY_PLANNING, "trailhead")

    def run(job: Job, now: datetime, outcome: str) -> None:
        claimed = store.claim_due(worker_id="staging", now=now, limit=100)
        assert any(row.id == job.id for row in claimed)
        for row in claimed:
            if row.id == job.id:
                store.complete(row.id, outcome, now=now, worker_id="staging")
            else:
                store.defer(row.id, row.run_at, reason="outside rehearsal arm")

    dossier = store.enqueue(
        Job(tenant_id=TENANT, project="trailhead", kind=JobKind.DOSSIER_ANALYSIS, run_at=at)
    )
    run(dossier, at, "dossier analysis: awaiting owner decision")
    first = tick(p, at)
    assert first is not None and first.run_at == at
    run(first, at, f"skipped: {MISSING_BRIEF_CHECKED_REASON}")
    saved = at + timedelta(minutes=1)
    later = tick(p, saved)
    assert later is not None and later.run_at == at + timedelta(hours=24)
    p = replace(p, launch_brief_ready=True)
    first_retry = tick(p, saved)
    assert first_retry is not None and (first_retry.id, first_retry.run_at) == (later.id, saved)
    run(first_retry, saved, "first proposal submitted; execution still requires approval")

    next_at = saved
    for sprint, gap in [(1, 24), (2, 48)]:
        pending = replace(p, ever_proposed=True, pending_proposal_sprint=sprint)
        approved_at = next_at + timedelta(minutes=1)
        assert tick(pending, approved_at) is None
        approved = replace(
            p,
            ever_proposed=True,
            launch_counted=sprint,
            last_proposal_resolved_at=approved_at,
            launch_unexecuted_sprint=sprint,
        )
        assert tick(approved, approved_at) is None
        # Work was picked up, but its PR still waits on the owner. The next
        # launch proposal may draft on schedule; approving it stays separate.
        p = replace(approved, launch_unexecuted_sprint=None, in_flight_sprint=sprint)
        scheduled = tick(p, approved_at)
        next_at = approved_at + timedelta(hours=gap)
        assert scheduled is not None and scheduled.run_at == next_at
        before_due = tick(p, next_at - timedelta(seconds=1))
        assert before_due is not None and before_due.run_at == next_at
        run(scheduled, next_at, "next proposal submitted; execution still requires approval")

    assert tick(replace(p, pending_proposal_sprint=3), next_at) is None
    untouched = store.next_due(other, JobKind.WEEKLY_PLANNING, "other")
    assert untouched is not None and untouched.run_at == at + timedelta(days=7)
