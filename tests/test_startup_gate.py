"""beta-startup-lifecycle: the startup gate in the scheduler and worker (S-2).

The scheduler and the worker ask the one authorization. A legacy project
runs exactly as before; an enrolled one in Beta gets no planning, scrum or
initiative, keeps its safety observation, and the generic dossier backstop
is off for it. Each test names the spec scenario it covers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from minions.jobs import Job, JobKind
from minions.jobs.fake import FakeJobStore
from minions.scheduled.scheduler import (
    STARTUP_HOLD_PREFIX,
    ProjectInput,
    SchedulerInputs,
    materialize_jobs,
)
from minions.scheduled.worker import JobDeferredError, WorkerDeps, run_worker_once
from minions.startup.authorize import StartupFacts
from minions.startup.gate import (
    HELD_PREFIX,
    JOB_ACTIONS,
    UNREADABLE_RETRY,
    filter_projects,
    gate_handler,
)
from minions.startup.model import StartupRecord

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
PID = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
CREATED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

LEGACY = StartupFacts(startup_mode="legacy", current_generation=1, record=None)
UNREADABLE = StartupFacts(startup_mode=None, current_generation=None, record=None, read_failed=True)


def in_beta(status: str = "running") -> StartupFacts:
    rec = StartupRecord(tenant_id=str(A), project_id=PID, generation=1, phase="beta", status=status)  # type: ignore[arg-type]
    return StartupFacts(startup_mode="beta", current_generation=1, record=rec)


def done() -> StartupFacts:
    rec = StartupRecord(
        tenant_id=str(A), project_id=PID, generation=1, phase="done", status="verified"
    )
    return StartupFacts(startup_mode="beta", current_generation=1, record=rec)


def project(name: str = "p", **kw: Any) -> ProjectInput:
    base: dict[str, Any] = {
        "tenant_id": A,
        "project": name,
        "created_at": CREATED,
        "sentry_repo": "o/r",
        "initiative_opt_in": True,
        "has_dossier": False,
    }
    base.update(kw)
    return ProjectInput(**base)


def kinds(store: FakeJobStore, name: str = "p") -> set[JobKind]:
    return {j.kind for j in store.all() if j.project == name and j.is_active}


def outcome_reasons(report: Any, kind: JobKind) -> list[str]:
    return [o.reason or "" for o in report.outcomes if o.kind == kind and o.action == "blocked"]


# ---- scheduling ----------------------------------------------------------------


def test_legacy_project_is_scheduled_exactly_as_before() -> None:
    """Scenario: Legacy project."""
    unread, legacy = FakeJobStore(), FakeJobStore()
    a = materialize_jobs(unread, SchedulerInputs(projects=[project(startup=None)]), NOW)
    b = materialize_jobs(legacy, SchedulerInputs(projects=[project(startup=LEGACY)]), NOW)
    assert kinds(unread) == kinds(legacy)
    assert [(o.kind, o.action) for o in a.outcomes] == [(o.kind, o.action) for o in b.outcomes]


def test_beta_holds_planning_scrum_and_initiative_and_keeps_the_sentry() -> None:
    """Scenarios: Scrum before discovery; Sentry finds a problem during Beta."""
    store = FakeJobStore()
    report = materialize_jobs(store, SchedulerInputs(projects=[project(startup=in_beta())]), NOW)
    got = kinds(store)
    assert JobKind.WEEKLY_PLANNING not in got
    assert JobKind.SCRUM not in got
    assert JobKind.INITIATIVE not in got
    assert JobKind.SITE_SENTRY in got
    for kind in (JobKind.WEEKLY_PLANNING, JobKind.SCRUM, JobKind.INITIATIVE):
        (reason,) = outcome_reasons(report, kind)
        assert reason.startswith(STARTUP_HOLD_PREFIX)


def test_a_held_scrum_does_not_advance_its_recurrence() -> None:
    """Scenario: Scrum before discovery (no recurrence advanced)."""
    store = FakeJobStore()
    for hour in range(3):
        materialize_jobs(
            store,
            SchedulerInputs(projects=[project(startup=in_beta())]),
            NOW + timedelta(hours=hour),
        )
    assert store.last_finished(A, JobKind.SCRUM, "p") is None
    assert not [j for j in store.all() if j.kind == JobKind.SCRUM]


def test_the_backstop_is_off_for_an_enrolled_project() -> None:
    """Scenario: Long wizard."""
    store = FakeJobStore()
    long_ago = NOW - timedelta(days=3)
    materialize_jobs(
        store,
        SchedulerInputs(
            projects=[project(created_at=long_ago, startup=in_beta("awaiting_completion"))]
        ),
        NOW,
    )
    assert JobKind.DOSSIER_ANALYSIS not in kinds(store)
    legacy = FakeJobStore()
    materialize_jobs(
        legacy, SchedulerInputs(projects=[project(created_at=long_ago, startup=LEGACY)]), NOW
    )
    assert JobKind.DOSSIER_ANALYSIS in kinds(legacy)


def test_an_unreadable_startup_state_holds_with_a_reason() -> None:
    """Scenario: Missing startup row."""
    store = FakeJobStore()
    report = materialize_jobs(store, SchedulerInputs(projects=[project(startup=UNREADABLE)]), NOW)
    assert not kinds(store) & {JobKind.WEEKLY_PLANNING, JobKind.SCRUM, JobKind.SITE_SENTRY}
    (reason,) = outcome_reasons(report, JobKind.WEEKLY_PLANNING)
    assert "could not be read" in reason


def test_a_sibling_keeps_its_cadence() -> None:
    """Scenario: Add Project with a running sibling."""
    store = FakeJobStore()
    materialize_jobs(
        store,
        SchedulerInputs(
            projects=[project("new", startup=in_beta()), project("old", startup=LEGACY)]
        ),
        NOW,
    )
    assert JobKind.WEEKLY_PLANNING in kinds(store, "old")
    assert JobKind.WEEKLY_PLANNING not in kinds(store, "new")


def test_a_done_project_plans_as_usual() -> None:
    """Scenario: Superseded generation (current generation done)."""
    store = FakeJobStore()
    materialize_jobs(store, SchedulerInputs(projects=[project(startup=done())]), NOW)
    assert JobKind.WEEKLY_PLANNING in kinds(store)
    assert JobKind.SCRUM in kinds(store)


# ---- execution ------------------------------------------------------------------


def _job(kind: JobKind, project: str | None = "p") -> Job:
    return Job(
        tenant_id=A, project=project, kind=kind, run_at=NOW, dedupe_key=f"k:{kind}:{project}"
    )


def test_a_held_job_finishes_without_running() -> None:
    calls: list[Job] = []

    def handler(job: Job) -> str:
        calls.append(job)
        return "ran"

    gated = gate_handler(JobKind.SCRUM, handler, facts_for=lambda _t, _p: in_beta())
    out = gated(_job(JobKind.SCRUM))
    assert out is not None and out.startswith(HELD_PREFIX) and calls == []
    legacy = gate_handler(JobKind.SCRUM, handler, facts_for=lambda _t, _p: LEGACY)
    assert legacy(_job(JobKind.SCRUM)) == "ran"


def test_observation_and_ungated_kinds_run() -> None:
    def handler(_job: Job) -> str:
        return "ran"

    sentry = gate_handler(JobKind.SITE_SENTRY, handler, facts_for=lambda _t, _p: in_beta())
    assert sentry(_job(JobKind.SITE_SENTRY)) == "ran"
    review = gate_handler(JobKind.PR_REVIEW, handler, facts_for=lambda _t, _p: UNREADABLE)
    assert review(_job(JobKind.PR_REVIEW, project=None)) == "ran"


def test_the_execute_sweep_skips_a_held_project_by_name() -> None:
    """Scenario: Initiative and an approved decision during Beta."""
    facts = {"new": in_beta(), "old": LEGACY}
    held: list[tuple[str, str]] = []
    kept = filter_projects(
        A, ["new", "old"], "execute_approved", facts_for=lambda _t, p: facts[p], held=held
    )
    assert kept == ["old"]
    assert [p for p, _ in held] == ["new"]


def test_facts_for_the_scheduler_answer_legacy_from_the_row() -> None:
    from minions.startup.gate import facts_by_project

    class Cur:
        def execute(self, *_a: Any) -> None:
            raise AssertionError("a legacy row needs no further read")

    rows = [(A, "old", PID, "legacy", 1)]
    got = facts_by_project(Cur(), rows)
    assert got[(A, "old")] == LEGACY


# ---- retest for the merge (Dec 28): nothing existing changes, nothing strands --


def _variants() -> list[ProjectInput]:
    """A spread of the shapes today's projects take in the scheduler."""
    week = NOW - timedelta(days=7)
    return [
        project("fresh", created_at=NOW - timedelta(hours=1)),
        project("old_no_dossier", created_at=NOW - timedelta(days=3)),
        project("dossier", has_dossier=True, ever_proposed=True),
        project("pending", has_dossier=True, ever_proposed=True, pending_proposal_sprint=4),
        project("in_flight", has_dossier=True, ever_proposed=True, in_flight_sprint=5),
        project("resolved", has_dossier=True, ever_proposed=True, last_proposal_resolved_at=week),
        project("hourly", has_dossier=True, ever_proposed=True, planning_cadence_hours=1),
        project("quiet", sentry_repo=None, initiative_opt_in=False, has_dossier=True),
    ]


def _snapshot(store: FakeJobStore) -> list[tuple[str | None, JobKind, datetime, str]]:
    return sorted(
        ((j.project, j.kind, j.run_at, j.dedupe_key) for j in store.all() if j.is_active),
        key=lambda t: (t[0] or "", t[1].value, t[2], t[3]),
    )


def test_every_shape_of_legacy_project_schedules_exactly_as_before() -> None:
    """Every job, due time and outcome matches the pre-gate scheduler, tick by tick."""
    before, after = FakeJobStore(), FakeJobStore()
    old = _variants()
    new = [ProjectInput(**{**p.__dict__, "startup": LEGACY}) for p in old]
    for hour in range(0, 48, 6):
        now = NOW + timedelta(hours=hour)
        a = materialize_jobs(before, SchedulerInputs(projects=old), now)
        b = materialize_jobs(after, SchedulerInputs(projects=new), now)
        assert [(o.project, o.kind, o.action, o.reason, o.run_at) for o in a.outcomes] == [
            (o.project, o.kind, o.action, o.reason, o.run_at) for o in b.outcomes
        ]
        assert _snapshot(before) == _snapshot(after)


def test_a_legacy_job_runs_its_handler_untouched() -> None:
    seen: list[Job] = []

    def handler(job: Job) -> str:
        seen.append(job)
        return "ran"

    for kind in JOB_ACTIONS:
        gated = gate_handler(kind, handler, facts_for=lambda _t, _p: LEGACY)
        assert gated(_job(kind)) == "ran"
    assert len(seen) == len(JOB_ACTIONS)


def test_an_unreadable_state_where_the_job_runs_defers_and_never_finishes() -> None:
    """A passing read failure must not count as the occurrence having run."""
    calls: list[Job] = []

    def handler(job: Job) -> str:
        calls.append(job)
        return "ran"

    for kind in JOB_ACTIONS:
        gated = gate_handler(kind, handler, facts_for=lambda _t, _p: UNREADABLE)
        with pytest.raises(JobDeferredError) as e:
            gated(_job(kind))
        assert e.value.delay == UNREADABLE_RETRY
    assert calls == []


def test_a_read_failure_in_the_worker_leaves_planning_on_its_cadence() -> None:
    """End to end through the worker: the planning job is deferred, not
    finished, so the next occurrence is not pushed a cadence out, and it
    runs once the state reads again."""
    store = FakeJobStore()
    materialize_jobs(store, SchedulerInputs(projects=[project(has_dossier=True)]), NOW)
    readable = {"ok": False}
    ran: list[Job] = []

    def plan(job: Job) -> str:
        ran.append(job)
        return "planned"

    def facts(_t: UUID, _p: str) -> StartupFacts:
        return LEGACY if readable["ok"] else UNREADABLE

    clock = {"now": NOW + timedelta(days=8)}
    deps = WorkerDeps(
        store=store,
        handlers={JobKind.WEEKLY_PLANNING: gate_handler(JobKind.WEEKLY_PLANNING, plan, facts)},
        clock=lambda: clock["now"],
        heartbeat_interval=3600,
    )
    first = run_worker_once(deps, worker_id="w")
    planning = [r for r in first.results if r.kind == JobKind.WEEKLY_PLANNING]
    assert planning and all(r.status == "deferred" for r in planning)
    assert ran == []
    assert store.last_finished(A, JobKind.WEEKLY_PLANNING, "p") is None

    readable["ok"] = True
    clock["now"] += UNREADABLE_RETRY + timedelta(seconds=1)
    second = run_worker_once(deps, worker_id="w")
    assert [r.status for r in second.results if r.kind == JobKind.WEEKLY_PLANNING] == ["succeeded"]
    assert len(ran) == 1


def test_a_hold_lifts_and_planning_resumes_without_a_lost_cycle() -> None:
    """A project held at scheduling time is planned on the very next tick
    once the hold lifts; holding never advanced its recurrence."""
    store = FakeJobStore()
    p = project(has_dossier=True)
    for hour in range(3):
        materialize_jobs(
            store,
            SchedulerInputs(projects=[ProjectInput(**{**p.__dict__, "startup": UNREADABLE})]),
            NOW + timedelta(hours=hour),
        )
    assert JobKind.WEEKLY_PLANNING not in kinds(store)
    materialize_jobs(
        store,
        SchedulerInputs(projects=[ProjectInput(**{**p.__dict__, "startup": LEGACY})]),
        NOW + timedelta(hours=3),
    )
    control = FakeJobStore()
    materialize_jobs(
        control,
        SchedulerInputs(projects=[ProjectInput(**{**p.__dict__, "startup": None})]),
        NOW + timedelta(hours=3),
    )
    assert _snapshot(store) == _snapshot(control)
