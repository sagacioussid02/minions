"""#543: a clone-health cooldown skip is a deferral, not a success.

Dot's retest scenario, end to end: a planning job whose clone attempt
fails is retried inside the #518 cooldown; the retry must not complete
as SUCCEEDED — that is what let the scheduler push the next run a whole
cadence (a week) past the cooldown expiry. The same job is deferred to
the authoritative deadline carried on the outcome, the scheduler keeps
it there, and at the deadline the repo is read again.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from minions.approval.store import DecisionStore
from minions.jobs import Job, JobKind, JobStatus, ritual_key
from minions.jobs.fake import FakeJobStore
from minions.models.decision import Decision
from minions.repo_health.store import CloneHealthStore
from minions.scheduled import run_weekly_planning
from minions.scheduled.scheduler import ProjectInput, SchedulerInputs, TenantInput, materialize_jobs
from minions.scheduled.worker import (
    JobDeferredError,
    WorkerDeps,
    make_planning_handler,
    run_worker_once,
)

TENANT = UUID("aaaaaaaa-0000-0000-0000-000000000001")
T0 = datetime(2026, 12, 31, 4, 0, tzinfo=UTC)
DEADLINE = datetime(2026, 12, 31, 5, 0, tzinfo=UTC)
PROJECT = "alpha"


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class _RecordingNotifier:
    def notify_approval_request(self, decision: Decision) -> None:
        pass

    def notify_decision_resolved(self, decision: Decision) -> None:
        pass

    def notify_text(self, *, subject: str, body: str) -> None:
        pass


def _planning_job(**overrides: Any) -> Job:
    base: dict[str, Any] = {
        "tenant_id": TENANT,
        "project": PROJECT,
        "kind": JobKind.WEEKLY_PLANNING,
        "run_at": T0,
    }
    base.update(overrides)
    return Job(**base)


def _handler(report: object) -> Any:
    return make_planning_handler(
        run_planning=lambda projects, job_id: report,
        pending_proposal=lambda tenant, slug: None,
        already_planned=lambda _: False,
    )


# ---- the handler translates a dated skip into a deferral ----------------------


def test_planning_handler_raises_a_deadline_deferral_for_a_cooldown_skip() -> None:
    outcome = SimpleNamespace(
        status="skipped",
        decision_id=None,
        error="repo still unreadable — planning is backing off",
        retry_after=DEADLINE,
    )
    handler = _handler(SimpleNamespace(outcomes=[outcome]))
    with pytest.raises(JobDeferredError) as excinfo:
        handler(_planning_job())
    assert excinfo.value.retry_at == DEADLINE


def test_planning_handler_still_completes_a_skip_without_a_deadline() -> None:
    # The needs-brief skip carries no deadline: it stays a completed
    # outcome, exactly as before #543.
    outcome = SimpleNamespace(
        status="skipped",
        decision_id=None,
        error="fresh project needs a launch brief before the crew can plan",
    )
    handler = _handler(SimpleNamespace(outcomes=[outcome]))
    assert (
        handler(_planning_job())
        == "skipped: fresh project needs a launch brief before the crew can plan"
    )


# ---- the worker defers to the carried deadline ---------------------------------


def _deps(store: FakeJobStore, handler: Any, clock: Clock) -> WorkerDeps:
    return WorkerDeps(
        store=store,
        handlers={JobKind.WEEKLY_PLANNING: handler},
        record_activity=lambda entry: None,
        clock=clock,
        heartbeat_interval=3600,
    )


def test_worker_defers_to_the_carried_deadline_not_the_default_delay() -> None:
    store = FakeJobStore()
    job = store.enqueue(_planning_job())

    def handler(j: Job) -> None:
        raise JobDeferredError("repo in clone-health cooldown", retry_at=DEADLINE)

    report = run_worker_once(_deps(store, handler, Clock()), worker_id="w")
    (result,) = report.results
    assert result.status == "deferred"
    assert result.job_id == job.id
    deferred = store.all()[0]
    assert deferred.status is JobStatus.PENDING
    assert deferred.run_at == DEADLINE
    assert deferred.attempts == 0  # the attempt is refunded


def test_worker_falls_back_to_the_delay_for_a_stale_deadline() -> None:
    store = FakeJobStore()
    store.enqueue(_planning_job())

    def handler(j: Job) -> None:
        raise JobDeferredError("stale deadline", retry_at=T0 - timedelta(hours=1))

    report = run_worker_once(_deps(store, handler, Clock()), worker_id="w")
    assert report.results[0].status == "deferred"
    # Never defer into the past (that would spin inside one pass):
    # the default delay applies instead.
    assert store.all()[0].run_at == T0 + timedelta(minutes=2)


# ---- Dot's retest, end to end ---------------------------------------------------


def _write_manifest(projects_dir: Path, name: str, source_path: Path) -> None:
    yaml_text = (
        f"name: {name}\n"
        "description: test fixture\n"
        "source:\n"
        "  kind: local\n"
        f"  path: {source_path}\n"
        "  default_branch: main\n"
        "weekly_budget_usd: 1.0\n"
        "monthly_budget_usd: 4.0\n"
        "owner: t@t\n"
    )
    (projects_dir / f"{name}.yaml").write_text(yaml_text)


def test_cooldown_skip_defers_instead_of_succeeding_a_week_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.scheduled import weekly_planning as wp

    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    src = tmp_path / PROJECT
    src.mkdir()
    _write_manifest(projects_dir, PROJECT, src)

    calls = 0

    def unreadable(*_a: object, **_k: object) -> object:
        nonlocal calls
        calls += 1
        raise RuntimeError("clone failed: repository not found")

    monkeypatch.setattr(wp, "build_profile", unreadable)
    health_path = tmp_path / "clone_health.json"
    health = CloneHealthStore(health_path)
    log = tmp_path / "activity.jsonl"

    def sweep(projects: list[str], job_id: str) -> object:
        return run_weekly_planning(
            projects_dir=projects_dir,
            store=DecisionStore(tmp_path / "decisions.json"),
            notifier=_RecordingNotifier(),
            dry_run=False,
            api_key="test",
            clone_health_store=health,
            activity_log_path=log,
        )

    handler = make_planning_handler(
        run_planning=sweep,
        pending_proposal=lambda tenant, slug: None,
        already_planned=lambda _: False,
    )
    store = FakeJobStore()
    job = store.enqueue(
        Job(
            tenant_id=TENANT,
            project=PROJECT,
            kind=JobKind.WEEKLY_PLANNING,
            run_at=datetime.now(UTC) - timedelta(seconds=1),
            dedupe_key=ritual_key(TENANT, PROJECT, JobKind.WEEKLY_PLANNING),
            payload={"source": "scheduler"},
        )
    )
    deps = WorkerDeps(
        store=store,
        handlers={JobKind.WEEKLY_PLANNING: handler, JobKind.SCRUM: lambda j: "recorded"},
        record_activity=lambda entry: None,
        heartbeat_interval=3600,
    )

    # 04:00 — the first clone attempt fails; the job retries with backoff.
    report = run_worker_once(deps, worker_id="w")
    (result,) = [r for r in report.results if r.job_id == job.id]
    assert result.status == "retrying"
    assert calls == 1
    state = health.get("", PROJECT)
    assert state is not None
    deadline = state.next_attempt_at
    assert deadline > datetime.now(UTC)

    # 04:05 — the retry lands inside the cooldown (which runs to 05:00).
    # Simulate the failure backoff having elapsed; the cooldown has not.
    store.reschedule(job.id, datetime.now(UTC))
    report = run_worker_once(deps, worker_id="w")
    (result,) = [r for r in report.results if r.job_id == job.id]
    assert result.status == "deferred"
    assert calls == 1  # no clone attempt was spent checking the cooldown
    (planning,) = [j for j in store.all() if j.kind == JobKind.WEEKLY_PLANNING]
    assert planning.id == job.id  # the same durable job, not a finished one
    assert planning.status is JobStatus.PENDING
    assert planning.finished_at is None
    assert planning.run_at == deadline  # the cooldown expiry, not next week
    assert planning.attempts == 1  # only the real failure counts as an attempt

    # The scheduler must keep that one job at the deadline — not mint the
    # next weekly occurrence and not drag the deferred job out to it.
    inputs = SchedulerInputs(
        projects=[
            ProjectInput(
                tenant_id=TENANT,
                project=PROJECT,
                created_at=datetime.now(UTC) - timedelta(days=7),
            )
        ],
        tenants=[TenantInput(tenant_id=TENANT)],
    )
    materialize_jobs(store, inputs, datetime.now(UTC))
    (planning,) = [j for j in store.all() if j.kind == JobKind.WEEKLY_PLANNING]
    assert planning.id == job.id
    assert planning.run_at == deadline

    # 05:00 — the cooldown expires; the same job runs and reads the repo
    # again (a changed failure here proves the read was really attempted).
    data = json.loads(health_path.read_text())
    for record in data.values():
        record["next_attempt_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    health_path.write_text(json.dumps(data))

    def unreadable_differently(*_a: object, **_k: object) -> object:
        nonlocal calls
        calls += 1
        raise RuntimeError("clone failed: authentication failed")

    monkeypatch.setattr(wp, "build_profile", unreadable_differently)
    store.reschedule(job.id, datetime.now(UTC))
    report = run_worker_once(deps, worker_id="w")
    (result,) = [r for r in report.results if r.job_id == job.id]
    assert result.status == "retrying"
    assert calls == 2
    state = health.get("", PROJECT)
    assert state is not None and state.failures == 2
