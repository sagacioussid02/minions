"""Stage tests for #533: a fresh launch, walked stage by stage.

The issue's acceptance checks, against the queue the surfaces read:

* after onboarding finishes and while the dossier is being worked on,
* with the dossier decision pending (the queue must not offer a planning
  time a week out, and a planning job claimed early must skip, not plan),
* after approving the dossier decision, and after declining it (in both
  cases the first planning run is scheduled from the decision),
* and on reload (materializing again changes nothing).

The GitHub side of the comparison is the dossier decision itself: it is
filed by the dossier flow when the PR opens (``dossiers/pr.ask_to_merge``),
so "the decision is pending" here is exactly "a real dossier PR awaits the
owner" there.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from minions.jobs import Job, JobKind, ritual_key
from minions.jobs.fake import FakeJobStore
from minions.scheduled.scheduler import (
    DOSSIER_WAITING_REASON,
    SCHEDULER_SOURCE,
    ProjectInput,
    SchedulerInputs,
    materialize_jobs,
)
from minions.scheduled.worker import make_planning_handler

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
T0 = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
PROJECT = "fresh-app"


def _project(**overrides: Any) -> ProjectInput:
    base: dict[str, Any] = {"tenant_id": A, "project": PROJECT, "created_at": T0}
    base.update(overrides)
    return ProjectInput(**base)


def _materialize(store: FakeJobStore, project: ProjectInput, now: datetime) -> Any:
    return materialize_jobs(store, SchedulerInputs(projects=[project], tenants=[]), now)


def _active(store: FakeJobStore, kind: JobKind) -> list[Job]:
    return [j for j in store.all() if j.kind == kind and j.project == PROJECT and j.is_active]


def _finish(store: FakeJobStore, job: Job, at: datetime) -> None:
    store.reschedule(job.id, at)
    claimed = store.claim_due(worker_id="w", now=at, limit=10)
    target = next(j for j in claimed if j.id == job.id)
    for other in claimed:
        if other.id != target.id:
            store.defer(other.id, other.run_at, reason="test")
    store.complete(target.id, now=at)


def test_fresh_launch_walks_the_dossier_gate() -> None:
    store = FakeJobStore()

    # -- Onboarding finished; the dossier analysis is under way. The analysis
    # queues planning + scrum run-now as it starts (dossier D6); the
    # scheduler adds nothing and moves nothing.
    store.enqueue(
        Job(
            tenant_id=A,
            project=PROJECT,
            kind=JobKind.WEEKLY_PLANNING,
            run_at=T0,
            dedupe_key=ritual_key(A, PROJECT, JobKind.WEEKLY_PLANNING),
            payload={"source": "dossier_analysis"},
            created_at=T0,
        )
    )
    _materialize(store, _project(), T0)
    (queued_planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert queued_planning.run_at == T0
    assert queued_planning.payload == {"source": "dossier_analysis"}
    assert len(_active(store, JobKind.SCRUM)) == 1

    # -- The dossier job succeeds and opens a real PR: the dossier decision
    # is now pending. The scheduler queues no planning job at the weekly
    # slot; its outcome names the actual blocker.
    report = _materialize(store, _project(dossier_pending=True), T0 + timedelta(minutes=20))
    blocked = [o for o in report.outcomes if o.action == "blocked"]
    assert [o.reason for o in blocked] == [DOSSIER_WAITING_REASON]
    assert list(_active(store, JobKind.WEEKLY_PLANNING)) == [queued_planning]

    # -- The early-queued planning job is claimed while the decision is
    # still pending: the worker skips it with the same words, and no
    # proposal is planned over the owner's head.
    planned: list[tuple[list[str], str]] = []

    def run_planning(projects: list[str], source_job_id: str) -> Any:
        planned.append((projects, source_job_id))
        return SimpleNamespace(outcomes=[])

    handler = make_planning_handler(
        run_planning=run_planning,
        pending_proposal=lambda t, p: None,
        already_planned=lambda job_id: False,
        dossier_gate=lambda t, p: True,
    )
    assert handler(queued_planning) == f"skipped: {DOSSIER_WAITING_REASON}"
    assert planned == []
    _finish(store, queued_planning, T0 + timedelta(minutes=25))

    # -- Reload while the decision is still pending: same state. No new
    # planning job appears; the finished skip is not resurrected.
    _materialize(store, _project(dossier_pending=True), T0 + timedelta(hours=3))
    assert _active(store, JobKind.WEEKLY_PLANNING) == []

    # -- The owner approves the dossier decision at T1. The first planning
    # run is scheduled from the decision — due now — not from creation + 7d.
    t1 = T0 + timedelta(hours=5)
    _materialize(store, _project(dossier_resolved_at=t1), t1)
    (first_planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert first_planning.run_at == t1
    assert first_planning.payload == {"source": SCHEDULER_SOURCE}
    assert first_planning.dedupe_key == ritual_key(A, PROJECT, JobKind.WEEKLY_PLANNING)

    # -- Reload after approval: the same job, the same time, nothing added.
    _materialize(store, _project(dossier_resolved_at=t1), t1)
    (again,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert again.id == first_planning.id
    assert again.run_at == t1


def test_declining_the_dossier_also_starts_first_planning() -> None:
    # Declining closes the PR and the crew still uses the dossier (the
    # decision's own rationale), so a rejection resolves the prerequisite
    # exactly like an approval: planning is anchored on the resolution.
    store = FakeJobStore()
    declined_at = T0 + timedelta(hours=2)
    _materialize(store, _project(dossier_resolved_at=declined_at), declined_at)
    (planning,) = _active(store, JobKind.WEEKLY_PLANNING)
    assert planning.run_at == declined_at
    assert planning.run_at != T0 + timedelta(days=7)
