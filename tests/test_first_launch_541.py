"""Walk the scheduler and planning worker through the first launch (#541)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from minions.dossiers.analysis import queue_next
from minions.jobs import Job, JobKind, ritual_key
from minions.jobs.fake import FakeJobStore
from minions.scheduled.scheduler import ProjectInput, SchedulerInputs, TenantInput, materialize_jobs
from minions.scheduled.worker import make_planning_handler

TENANT = UUID("aaaaaaaa-0000-0000-0000-000000000001")
T0 = datetime(2026, 12, 19, 9, tzinfo=UTC)
PROJECT = "fresh-app"


@pytest.mark.parametrize("dossier_outcome", ["pending", "unpublished", "analysis_failed"])
def test_first_planning_promotes_same_job_and_submits_only_a_proposal(dossier_outcome: str) -> None:
    store = FakeJobStore()
    project = ProjectInput(tenant_id=TENANT, project=PROJECT, created_at=T0)
    tenant = TenantInput(tenant_id=TENANT)
    inputs = SchedulerInputs(projects=[project], tenants=[tenant])
    materialize_jobs(store, inputs, T0)
    old = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, PROJECT)
    assert old is not None and old.run_at == T0 + timedelta(days=7)

    analysis = store.enqueue(
        Job(tenant_id=TENANT, project=PROJECT, kind=JobKind.DOSSIER_ANALYSIS, run_at=T0)
    )
    at = T0 + timedelta(minutes=2)
    assert store.claim_due(worker_id="w", now=at)[0].id == analysis.id
    report = materialize_jobs(store, inputs, at)
    assert any(o.action == "blocked" and o.kind == JobKind.WEEKLY_PLANNING for o in report.outcomes)
    # Production analysis calls queue_next even on a final failure; the fallback
    # uses the repo profile instead of an unverified dossier.
    assert JobKind.WEEKLY_PLANNING.value not in queue_next(store, TENANT, PROJECT, at)
    decision = {"type": "dossier_merge", "status": dossier_outcome}
    if dossier_outcome == "analysis_failed":
        store.fail(analysis.id, "could not verify dossier", now=at, worker_id="w", final=True)
    else:
        note = "dossier analysis drafted: verified"
        if dossier_outcome == "pending":
            note += "; PR #1 open, the owner is asked"
            tenant = TenantInput(tenant_id=TENANT, dossier_waiting=1)
            inputs = SchedulerInputs(projects=[project], tenants=[tenant])
        store.complete(analysis.id, note, now=at, worker_id="w")

    materialize_jobs(store, inputs, at)
    materialize_jobs(store, inputs, at)  # another tick must not mint another job
    planned = [j for j in store.all() if j.kind == JobKind.WEEKLY_PLANNING]
    assert len(planned) == 1 and planned[0].id == old.id and planned[0].run_at == at

    proposals: list[tuple[str, str]] = []

    def draft(projects: list[str], job_id: str) -> SimpleNamespace:
        assert projects == [f"{TENANT}:{PROJECT}"]
        assert decision["status"] == dossier_outcome
        proposals.append((job_id, "pending"))
        return SimpleNamespace(
            outcomes=[SimpleNamespace(status="submitted", decision_id="p1", error=None)]
        )

    handler = make_planning_handler(
        run_planning=draft,
        pending_proposal=lambda tenant, slug: 1 if proposals else None,
        already_planned=lambda _: False,
    )
    jobs = store.claim_due(worker_id="w", now=at)
    claimed = next(j for j in jobs if j.id == old.id)
    store.complete(claimed.id, handler(claimed), now=at, worker_id="w")
    materialize_jobs(
        store,
        SchedulerInputs(
            projects=[
                ProjectInput(
                    tenant_id=TENANT,
                    project=PROJECT,
                    created_at=T0,
                    pending_proposal_sprint=1,
                    ever_proposed=True,
                )
            ],
            tenants=[tenant],
        ),
        at,
    )
    assert proposals == [(str(old.id), "pending")]
    assert decision["status"] == dossier_outcome
    assert store.next_due(TENANT, JobKind.WEEKLY_PLANNING, PROJECT) is None
    assert store.next_due(TENANT, JobKind.EXECUTE_APPROVED) is None


def test_recovers_an_old_dossier_gate_skip_without_resolving_the_decision() -> None:
    store = FakeJobStore()
    analysis = store.enqueue(
        Job(tenant_id=TENANT, project=PROJECT, kind=JobKind.DOSSIER_ANALYSIS, run_at=T0)
    )
    assert store.claim_due(worker_id="w", now=T0)[0].id == analysis.id
    store.complete(analysis.id, "dossier analysis drafted: PR #1 open", now=T0, worker_id="w")
    skipped_at = T0 + timedelta(minutes=3)
    skipped = store.enqueue(
        Job(
            tenant_id=TENANT,
            project=PROJECT,
            kind=JobKind.WEEKLY_PLANNING,
            run_at=skipped_at,
            dedupe_key=ritual_key(TENANT, PROJECT, JobKind.WEEKLY_PLANNING),
        )
    )
    assert store.claim_due(worker_id="w", now=skipped_at)[0].id == skipped.id
    store.complete(
        skipped.id,
        "skipped: waiting on your decision on the project dossier",
        worker_id="w",
        now=skipped_at,
    )
    when = T0 + timedelta(days=1)
    materialize_jobs(
        store,
        SchedulerInputs(
            projects=[ProjectInput(tenant_id=TENANT, project=PROJECT, created_at=T0)], tenants=[]
        ),
        when,
    )
    planned = store.next_due(TENANT, JobKind.WEEKLY_PLANNING, PROJECT)
    assert planned is not None and planned.id != skipped.id and planned.run_at == when
