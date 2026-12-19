"""Worker behaviour (epic #212, WS3). See design.md C5 and the "Retries and
dead-lettering", "Failures are never reported as success", "Serialized
execution per tenant", "Idempotent planning" and "Every outcome is visible"
requirements in specs/control-plane/spec.md.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from typer.testing import CliRunner

from minions.activity import ActivityEntry
from minions.db import connection
from minions.jobs import Job, JobKind, JobStatus
from minions.jobs.fake import FakeJobStore
from minions.scheduled.worker import (
    JobDeferredError,
    JobFailedError,
    WorkerDeps,
    make_execute_handler,
    make_planning_handler,
    make_pr_sync_handler,
    make_scrum_handler,
    run_worker_once,
)

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class Notes:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def notify_text(self, *, subject: str, body: str) -> None:
        self.sent.append((subject, body))


def _deps(store: FakeJobStore, handlers: dict[JobKind, Any], **kw: Any) -> WorkerDeps:
    activity: list[ActivityEntry] = kw.pop("activity", [])
    return WorkerDeps(
        store=store,
        handlers=handlers,
        record_activity=activity.append,
        clock=kw.pop("clock", Clock()),
        heartbeat_interval=kw.pop("heartbeat_interval", 3600),
        **kw,
    )


def _job(kind: JobKind = JobKind.SCRUM, **overrides: Any) -> Job:
    base: dict[str, Any] = {"tenant_id": A, "project": "p", "kind": kind, "run_at": T0}
    base.update(overrides)
    return Job(**base)


def _only(store: FakeJobStore) -> Job:
    (job,) = store.all()
    return job


# ---- loop basics -------------------------------------------------------------


def test_each_kind_runs_its_handler_inside_the_tenant_scope() -> None:
    store = FakeJobStore()
    seen: list[tuple[JobKind, str | None]] = []

    def handler(job: Job) -> str:
        seen.append((job.kind, connection._active_tenant.get()))
        return "ok"

    for kind in JobKind:
        store.enqueue(_job(kind=kind, project="p" if kind != JobKind.PR_SYNC else None))
    report = run_worker_once(_deps(store, dict.fromkeys(JobKind, handler)), worker_id="w")

    assert {k for k, _ in seen} == set(JobKind)
    assert all(scope == str(A) for _, scope in seen)
    assert report.count("succeeded") == len(JobKind)
    assert connection._active_tenant.get() is None


def test_success_completes_with_the_outcome_and_writes_activity() -> None:
    store = FakeJobStore()
    activity: list[ActivityEntry] = []
    store.enqueue(_job())
    run_worker_once(
        _deps(store, {JobKind.SCRUM: lambda j: "recorded"}, activity=activity), worker_id="w"
    )
    job = _only(store)
    assert job.status is JobStatus.SUCCEEDED
    assert job.outcome == "recorded"
    (entry,) = activity
    assert entry.event == "job_succeeded"
    assert entry.tenant_id == str(A)
    assert entry.extra is not None
    assert entry.extra["outcome"] == "recorded"


def test_once_drains_only_due_jobs() -> None:
    store = FakeJobStore()
    store.enqueue(_job(project="due"))
    store.enqueue(_job(project="later", run_at=T0 + timedelta(hours=1)))
    report = run_worker_once(_deps(store, {JobKind.SCRUM: lambda j: None}), worker_id="w")
    assert [r.project for r in report.results] == ["due"]
    later = [j for j in store.all() if j.project == "later"][0]
    assert later.status is JobStatus.PENDING


def test_jobs_are_claimed_one_at_a_time() -> None:
    """A19: jobs waiting behind a long run stay pending, so they can't be reaped."""
    store = FakeJobStore()
    for name in ("a", "b", "c"):
        store.enqueue(_job(project=name))
    statuses_during_first: list[list[JobStatus]] = []

    def handler(job: Job) -> None:
        if job.project == "a":
            statuses_during_first.append([j.status for j in store.all() if j.project in ("b", "c")])

    run_worker_once(_deps(store, {JobKind.SCRUM: handler}), worker_id="w")
    assert statuses_during_first == [[JobStatus.PENDING, JobStatus.PENDING]]


def test_the_time_budget_stops_claiming() -> None:
    store = FakeJobStore()
    for name in ("a", "b"):
        store.enqueue(_job(project=name))
    ticks = iter([0.0, 0.0, 0.0, 0.0, 99.0, 99.0])
    report = run_worker_once(
        _deps(store, {JobKind.SCRUM: lambda j: None}, monotonic=lambda: next(ticks)),
        worker_id="w",
        max_seconds=10,
    )
    assert len(report.results) == 1
    assert report.stopped_for_time


def test_materialize_runs_first_and_its_failure_does_not_stop_jobs() -> None:
    store = FakeJobStore()
    order: list[str] = []
    store.enqueue(_job())

    def materialize(now: datetime) -> None:
        order.append("materialize")
        raise RuntimeError("db hiccup")

    def handler(job: Job) -> None:
        order.append("job")

    report = run_worker_once(
        _deps(store, {JobKind.SCRUM: handler}, materialize=materialize), worker_id="w"
    )
    assert order == ["materialize", "job"]
    assert report.materialize_error == "RuntimeError: db hiccup"


def test_stale_jobs_are_reaped_before_claiming() -> None:
    store = FakeJobStore()
    store.enqueue(_job())
    assert store.claim_due(worker_id="crashed", now=T0)
    clock = Clock()
    clock.now = T0 + timedelta(minutes=30)
    report = run_worker_once(
        _deps(store, {JobKind.SCRUM: lambda j: "ok"}, clock=clock), worker_id="w"
    )
    assert report.reaped == 1
    assert _only(store).status is JobStatus.SUCCEEDED


# ---- failures ----------------------------------------------------------------


def test_a_raising_handler_retries_then_goes_dead_and_notifies() -> None:
    store = FakeJobStore()
    activity: list[ActivityEntry] = []
    notes = Notes()
    clock = Clock()
    store.enqueue(_job())

    def broken(job: Job) -> None:
        raise ValueError("token ghs_abcdefghijklmnop1234 rejected")

    deps = _deps(store, {JobKind.SCRUM: broken}, activity=activity, notifier=notes, clock=clock)
    for _ in range(3):
        run_worker_once(deps, worker_id="w")
        job = _only(store)
        clock.now = job.run_at

    job = _only(store)
    assert job.status is JobStatus.DEAD
    assert job.attempts == 3
    assert job.last_error == "ValueError: token ghs_*** rejected"
    assert [e.event for e in activity] == ["job_retrying", "job_retrying", "job_dead"]
    assert all("ghs_abc" not in (e.error or "") for e in activity)
    (subject, body) = notes.sent[0]
    assert "job dead: scrum" in subject
    assert "ghs_***" in body
    assert len(notes.sent) == 1


def test_retries_follow_the_backoff() -> None:
    store = FakeJobStore()
    clock = Clock()
    store.enqueue(_job())
    deps = _deps(
        store, {JobKind.SCRUM: lambda j: (_ for _ in ()).throw(JobFailedError("x"))}, clock=clock
    )
    run_worker_once(deps, worker_id="w")
    assert _only(store).run_at == T0 + timedelta(minutes=5)
    clock.now = T0 + timedelta(minutes=5)
    run_worker_once(deps, worker_id="w")
    assert _only(store).run_at == T0 + timedelta(minutes=35)


def test_a_deferred_job_keeps_its_attempt() -> None:
    store = FakeJobStore()
    store.enqueue(_job())

    def busy(job: Job) -> None:
        raise JobDeferredError("lock busy")

    report = run_worker_once(_deps(store, {JobKind.SCRUM: busy}), worker_id="w")
    job = _only(store)
    assert report.results[0].status == "deferred"
    assert job.status is JobStatus.PENDING
    assert job.attempts == 0
    assert job.run_at == T0 + timedelta(minutes=2)


def test_an_unknown_kind_fails_the_job() -> None:
    store = FakeJobStore()
    store.enqueue(_job())
    run_worker_once(_deps(store, {}), worker_id="w")
    assert "no handler" in (_only(store).last_error or "")


# ---- forced errors (acceptance hook) -------------------------------------------


def test_force_error_is_ignored_unless_enabled() -> None:
    store = FakeJobStore()
    store.enqueue(_job(payload={"force_error": "acceptance test"}))
    run_worker_once(_deps(store, {JobKind.SCRUM: lambda j: "ok"}), worker_id="w")
    assert _only(store).status is JobStatus.SUCCEEDED


def test_force_error_fails_the_job_when_enabled() -> None:
    store = FakeJobStore()
    ran: list[bool] = []
    store.enqueue(_job(payload={"force_error": "acceptance test"}))
    run_worker_once(
        _deps(store, {JobKind.SCRUM: lambda j: ran.append(True)}, allow_forced_errors=True),
        worker_id="w",
    )
    assert _only(store).last_error == "acceptance test"
    assert ran == []


# ---- heartbeat -------------------------------------------------------------


def test_the_heartbeat_beats_while_a_handler_runs() -> None:
    store = FakeJobStore()
    store.enqueue(_job())
    beats: list[datetime] = []
    original = store.heartbeat

    def spy(job_id: UUID, **kw: Any) -> None:
        beats.append(kw["now"])
        original(job_id, **kw)

    store.heartbeat = spy  # type: ignore[method-assign]
    run_worker_once(
        _deps(store, {JobKind.SCRUM: lambda j: time.sleep(0.2)}, heartbeat_interval=0.02),
        worker_id="w",
    )
    assert len(beats) >= 3
    assert threading.active_count() < 50  # the beat thread was joined


# ---- planning handler (A14, A16, A11, A17) -----------------------------------------


def _planning(report: Any = None, *, pending: int | None = None, planned: bool = False) -> Any:
    calls: list[tuple[list[str], str]] = []

    def run(projects: list[str], source_job_id: str) -> Any:
        calls.append((projects, source_job_id))
        return report

    handler = make_planning_handler(
        run_planning=run,
        pending_proposal=lambda t, p: pending,
        already_planned=lambda job_id: planned,
    )
    return handler, calls


def _outcome(status: str, error: str | None = None, decision_id: str | None = None) -> Any:
    return SimpleNamespace(status=status, error=error, decision_id=decision_id)


def test_planning_passes_the_compound_key_and_job_id() -> None:
    job = _job(JobKind.WEEKLY_PLANNING, project="demo-site")
    handler, calls = _planning(SimpleNamespace(outcomes=[_outcome("submitted", decision_id="d1")]))
    assert handler(job) == "submitted proposal d1"
    assert calls == [([f"{A}:demo-site"], str(job.id))]


def test_a_planning_error_outcome_fails_the_job() -> None:
    handler, _ = _planning(SimpleNamespace(outcomes=[_outcome("error", "LLM 529 overloaded")]))
    with pytest.raises(JobFailedError, match="LLM 529 overloaded"):
        handler(_job(JobKind.WEEKLY_PLANNING))


def test_budget_throttling_counts_as_success() -> None:
    handler, _ = _planning(
        SimpleNamespace(outcomes=[_outcome("throttled", "budget breach (96% of $2.00/mo)")])
    )
    assert handler(_job(JobKind.WEEKLY_PLANNING)) == "throttled: budget breach (96% of $2.00/mo)"


def test_planning_is_skipped_while_a_proposal_is_pending() -> None:
    handler, calls = _planning(pending=3)
    assert handler(_job(JobKind.WEEKLY_PLANNING)) == "skipped: proposal pending (Sprint 3)"
    assert calls == []


def test_first_planning_is_skipped_while_the_dossier_decision_is_pending() -> None:
    # #533: a planning job queued before the dossier ask existed (the
    # analysis queues one as it stores the draft) must not plan over the
    # owner's pending decision.
    calls: list[tuple[list[str], str]] = []

    def run(projects: list[str], source_job_id: str) -> Any:
        calls.append((projects, source_job_id))
        return SimpleNamespace(outcomes=[_outcome("submitted", decision_id="d1")])

    handler = make_planning_handler(
        run_planning=run,
        pending_proposal=lambda t, p: None,
        already_planned=lambda job_id: False,
        dossier_gate=lambda t, p: True,
    )
    assert (
        handler(_job(JobKind.WEEKLY_PLANNING))
        == "skipped: waiting on your decision on the project dossier"
    )
    assert calls == []


def test_planning_runs_when_the_dossier_gate_is_open() -> None:
    gated = make_planning_handler(
        run_planning=lambda projects, source_job_id: SimpleNamespace(
            outcomes=[_outcome("submitted", decision_id="d1")]
        ),
        pending_proposal=lambda t, p: None,
        already_planned=lambda job_id: False,
        dossier_gate=lambda t, p: False,
    )
    assert gated(_job(JobKind.WEEKLY_PLANNING)) == "submitted proposal d1"


def test_a_retry_does_not_plan_twice() -> None:
    handler, calls = _planning(planned=True)
    assert "already planned" in (handler(_job(JobKind.WEEKLY_PLANNING)) or "")
    assert calls == []


# ---- planning lock (#399: the pending guard is check-then-act) ----------------


def _lock_stub(events: list[str], *, acquired: bool) -> Any:
    @contextmanager
    def lock(tenant_id: UUID) -> Iterator[bool]:
        events.append(f"lock:{tenant_id}")
        try:
            yield acquired
        finally:
            events.append("unlock")

    return lock


def test_planning_defers_when_another_planning_pass_holds_the_lock() -> None:
    # Parallel workers are by design (dispatcher.yml); without the lock two
    # planning passes both pass the pending guard and mint two proposals.
    events: list[str] = []
    calls: list[tuple[list[str], str]] = []

    def run(projects: list[str], source_job_id: str) -> Any:
        calls.append((projects, source_job_id))
        return SimpleNamespace(outcomes=[_outcome("submitted", decision_id="d1")])

    handler = make_planning_handler(
        run_planning=run,
        pending_proposal=lambda t, p: events.append("pending") or None,  # type: ignore[func-returns-value]
        already_planned=lambda job_id: False,
        lock=_lock_stub(events, acquired=False),
    )
    with pytest.raises(JobDeferredError, match="planning pass"):
        handler(_job(JobKind.WEEKLY_PLANNING, project="demo-site"))
    assert calls == []
    # The guard is not even consulted outside the lock.
    assert events == [f"lock:{A}", "unlock"]


def test_planning_checks_pending_inside_the_lock() -> None:
    events: list[str] = []

    def pending(t: UUID, p: str) -> int | None:
        events.append("pending")
        return None

    handler = make_planning_handler(
        run_planning=lambda projects, job_id: SimpleNamespace(
            outcomes=[_outcome("submitted", decision_id="d1")]
        ),
        pending_proposal=pending,
        already_planned=lambda job_id: False,
        lock=_lock_stub(events, acquired=True),
    )
    assert handler(_job(JobKind.WEEKLY_PLANNING, project="demo-site")) == "submitted proposal d1"
    assert events == [f"lock:{A}", "pending", "unlock"]


def test_planning_for_a_missing_project_fails() -> None:
    handler, _ = _planning(SimpleNamespace(outcomes=[]))
    with pytest.raises(JobFailedError, match="not found"):
        handler(_job(JobKind.WEEKLY_PLANNING))


# ---- scrum handler -----------------------------------------------------------------


def test_a_scrum_error_outcome_fails_the_job() -> None:
    handler = make_scrum_handler(
        run_scrum=lambda p: SimpleNamespace(outcomes=[_outcome("error", "boom")])
    )
    with pytest.raises(JobFailedError, match="boom"):
        handler(_job())
    ok = make_scrum_handler(run_scrum=lambda p: SimpleNamespace(outcomes=[_outcome("recorded")]))
    assert ok(_job()) == "recorded"


# ---- execute handler (A15) -------------------------------------------------------


def _execute_report(*statuses: str) -> Any:
    outcomes = [SimpleNamespace(status=s, project="p", reason=f"{s} reason") for s in statuses]
    return SimpleNamespace(
        outcomes=outcomes,
        executed=statuses.count("executed"),
        skipped=statuses.count("skipped"),
        throttled=statuses.count("throttled"),
    )


@contextmanager
def _lock(granted: bool) -> Iterator[bool]:
    yield granted


def test_execute_runs_the_tenant_pass_under_the_lock() -> None:
    calls: list[list[str]] = []

    def execute(projects: list[str]) -> Any:
        calls.append(projects)
        return _execute_report("executed", "throttled")

    handler = make_execute_handler(
        tenant_projects=lambda t: ["p1", "p2"], execute=execute, lock=lambda t: _lock(True)
    )
    assert handler(_job(JobKind.EXECUTE_APPROVED, project=None)) == (
        "executed 1, skipped 0, throttled 1"
    )
    assert calls == [[f"{A}:p1", f"{A}:p2"]]


def test_a_busy_execute_lock_defers() -> None:
    handler = make_execute_handler(
        tenant_projects=lambda t: ["p"],
        execute=lambda p: pytest.fail("must not run without the lock"),
        lock=lambda t: _lock(False),
    )
    with pytest.raises(JobDeferredError):
        handler(_job(JobKind.EXECUTE_APPROVED, project=None))


def test_an_errored_engineer_run_fails_the_execute_job() -> None:
    handler = make_execute_handler(
        tenant_projects=lambda t: ["p"],
        execute=lambda p: _execute_report("executed", "error"),
        lock=lambda t: _lock(True),
    )
    with pytest.raises(JobFailedError, match="error reason"):
        handler(_job(JobKind.EXECUTE_APPROVED, project=None))


def test_two_execute_jobs_for_one_tenant_never_run_together() -> None:
    """With a real per-tenant lock, the second job defers instead of running."""
    store = FakeJobStore()
    held: set[UUID] = set()
    gate = threading.Lock()

    @contextmanager
    def tenant_lock(tenant_id: UUID) -> Iterator[bool]:
        with gate:
            granted = tenant_id not in held
            if granted:
                held.add(tenant_id)
        try:
            yield granted
        finally:
            if granted:
                held.discard(tenant_id)

    inside = threading.Event()
    release = threading.Event()
    executed: list[str] = []

    def execute(projects: list[str]) -> Any:
        executed.append("run")
        inside.set()
        release.wait(2)
        return _execute_report("executed")

    handler = make_execute_handler(
        tenant_projects=lambda t: ["p"], execute=execute, lock=tenant_lock
    )
    store.enqueue(_job(JobKind.EXECUTE_APPROVED, project=None, dedupe_key="d1"))
    store.enqueue(_job(JobKind.EXECUTE_APPROVED, project=None, dedupe_key="d2"))
    deps = _deps(store, {JobKind.EXECUTE_APPROVED: handler})

    first = threading.Thread(target=run_worker_once, args=(deps,), kwargs={"worker_id": "w1"})
    first.start()
    inside.wait(2)
    second = run_worker_once(deps, worker_id="w2")
    release.set()
    first.join(5)

    assert executed == ["run"]
    assert [r.status for r in second.results] == ["deferred"]


# ---- pr sync handler -----------------------------------------------------------------


def _sync_outcome(error: str | None = None, *, changed: bool = False, n: int = 1) -> Any:
    return SimpleNamespace(
        project="demo-site",
        pr_url=f"https://github.com/o/r/pull/{n}",
        error=error,
        changed=changed,
    )


def test_a_clean_pr_sync_succeeds_with_its_counts() -> None:
    handler = make_pr_sync_handler(
        sync=lambda t: SimpleNamespace(outcomes=[_sync_outcome(changed=True), _sync_outcome(n=2)])
    )
    assert handler(_job(JobKind.PR_SYNC, project=None)) == "synced 2 PRs: 1 changed"


def test_a_pr_sync_with_errors_fails_and_names_them() -> None:
    """#233: "succeeded with 23 errors" must never happen again."""
    handler = make_pr_sync_handler(
        sync=lambda t: SimpleNamespace(
            outcomes=[_sync_outcome(changed=True), _sync_outcome("GitHub 502", n=3)]
        )
    )
    with pytest.raises(
        JobFailedError,
        match=r"1 of 2 PRs could not be synced: https://github.com/o/r/pull/3: GitHub 502",
    ):
        handler(_job(JobKind.PR_SYNC, project=None))


def test_a_pr_sync_error_list_is_capped() -> None:
    handler = make_pr_sync_handler(
        sync=lambda t: SimpleNamespace(outcomes=[_sync_outcome("boom", n=i) for i in range(23)])
    )
    with pytest.raises(JobFailedError, match=r"23 of 23 PRs .* \(\+18 more\)$"):
        handler(_job(JobKind.PR_SYNC, project=None))


# ---- CLI -----------------------------------------------------------------------------


def test_the_worker_refuses_to_run_without_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.__main__ import app

    monkeypatch.setattr("minions.jobs.store_factory.has_database_url", lambda: False)
    monkeypatch.delenv("MINIONS_STORE_BACKEND", raising=False)
    result = CliRunner().invoke(app, ["worker", "--once"])
    assert result.exit_code == 1
    assert "needs Postgres" in result.output


def test_the_worker_applies_migrations_before_any_job(monkeypatch: pytest.MonkeyPatch) -> None:
    import minions.__main__ as cli

    order: list[str] = []
    store = FakeJobStore()
    monkeypatch.setattr("minions.jobs.store_factory.make_job_store", lambda: store)
    monkeypatch.setattr("minions.jobs.store_factory.is_durable", lambda s: True)
    monkeypatch.setattr(cli, "_apply_pending_migrations", lambda: order.append("migrate"))
    monkeypatch.setattr(cli, "get_anthropic_api_key", lambda: "k")
    monkeypatch.setattr(
        "minions.scheduled.scheduler.load_scheduler_inputs",
        lambda: (
            order.append("schedule")
            or __import__(
                "minions.scheduled.scheduler", fromlist=["SchedulerInputs"]
            ).SchedulerInputs()
        ),
    )
    result = CliRunner().invoke(cli.app, ["worker", "--once", "--worker-id", "t"])
    assert result.exit_code == 0, result.output
    assert order == ["migrate", "schedule"]
    assert "Worker t" in result.output


def test_a_submitted_proposal_with_a_failed_notification_says_so() -> None:
    """#226: the job succeeds (the proposal exists) but its outcome is loud."""
    handler, _ = _planning(
        SimpleNamespace(
            outcomes=[
                SimpleNamespace(
                    status="submitted",
                    decision_id="d1",
                    error="owner notification FAILED: Connection unexpectedly closed",
                )
            ]
        )
    )
    assert handler(_job(JobKind.WEEKLY_PLANNING)) == (
        "submitted proposal d1; owner notification FAILED: Connection unexpectedly closed"
    )


def test_site_check_success_is_quiet_but_its_failure_is_not() -> None:
    # A site_sentry tick runs every 10 minutes; "done" rows would bury rituals (#262).
    store = FakeJobStore()
    activity: list[ActivityEntry] = []
    store.enqueue(_job(JobKind.SITE_SENTRY))
    run_worker_once(
        _deps(store, {JobKind.SITE_SENTRY: lambda j: "1 checks ok"}, activity=activity),
        worker_id="w",
    )
    assert _only(store).status is JobStatus.SUCCEEDED
    assert _only(store).outcome == "1 checks ok"
    assert activity == []

    def boom(_: Job) -> str:
        raise RuntimeError("probe crashed")

    store2 = FakeJobStore()
    store2.enqueue(_job(JobKind.SITE_SENTRY, max_attempts=1))
    run_worker_once(_deps(store2, {JobKind.SITE_SENTRY: boom}, activity=activity), worker_id="w")
    assert [e.event for e in activity] == ["job_dead"]


def test_job_events_carry_duration_and_actions_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_RUN_ID", "4242")
    store = FakeJobStore()
    store.enqueue(_job())
    activity: list[ActivityEntry] = []
    run_worker_once(
        _deps(store, {JobKind.SCRUM: lambda _j: "ok"}, activity=activity), worker_id="w"
    )
    ev = next(a for a in activity if a.event == "job_succeeded")
    assert ev.extra is not None
    assert ev.extra["actions_run_id"] == "4242"
    assert isinstance(ev.extra["duration_seconds"], float)


# ---- #410: a guardrail-blocked engineer run is not a success ---------------------


def _blocked_report(*statuses: str) -> Any:
    """Like ``_execute_report``; a ``blocked`` entry is a crew skip that opened no PR."""
    outcomes = [
        SimpleNamespace(
            status="skipped" if s == "blocked" else s,
            project="p",
            reason="claim check failed twice; no PR opened: CI file missing"
            if s == "blocked"
            else f"{s} reason",
            blocked=s == "blocked",
        )
        for s in statuses
    ]
    return SimpleNamespace(
        outcomes=outcomes,
        executed=statuses.count("executed"),
        skipped=statuses.count("blocked") + statuses.count("skipped"),
        throttled=statuses.count("throttled"),
    )


def test_an_all_blocked_engineer_run_is_not_a_success() -> None:
    handler = make_execute_handler(
        tenant_projects=lambda t: ["p"],
        execute=lambda p: _blocked_report("blocked"),
        lock=lambda t: _lock(True),
    )
    with pytest.raises(JobFailedError, match="no PR opened: p: claim check failed twice.*unblock"):
        handler(_job(JobKind.EXECUTE_APPROVED, project=None))


def test_a_blocked_engineer_run_goes_dead_on_the_first_try() -> None:
    store = FakeJobStore()
    activity: list[ActivityEntry] = []
    store.enqueue(_job(JobKind.EXECUTE_APPROVED, project=None))
    handler = make_execute_handler(
        tenant_projects=lambda t: ["p"],
        execute=lambda p: _blocked_report("blocked"),
        lock=lambda t: _lock(True),
    )
    deps = _deps(store, {JobKind.EXECUTE_APPROVED: handler}, activity=activity)
    run_worker_once(deps, worker_id="w")
    job = _only(store)
    assert job.status is JobStatus.DEAD
    assert job.attempts == 1
    assert "claim check failed twice" in (job.last_error or "")
    assert [e.event for e in activity] == ["job_dead"]


def test_a_benign_skip_alone_still_succeeds() -> None:
    handler = make_execute_handler(
        tenant_projects=lambda t: ["p"],
        execute=lambda p: _blocked_report("skipped"),
        lock=lambda t: _lock(True),
    )
    assert handler(_job(JobKind.EXECUTE_APPROVED, project=None)) == (
        "executed 0, skipped 1, throttled 0"
    )


def test_a_blocked_task_next_to_a_shipped_one_is_reported_in_the_outcome() -> None:
    handler = make_execute_handler(
        tenant_projects=lambda t: ["p"],
        execute=lambda p: _blocked_report("executed", "blocked"),
        lock=lambda t: _lock(True),
    )
    out = handler(_job(JobKind.EXECUTE_APPROVED, project=None))
    assert out is not None
    assert out.startswith("executed 1, skipped 1, throttled 0, blocked 1")
