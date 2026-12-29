"""One cadence resolver for the window and for recurrence (clean-sprint
unblock PR-B, design D-B).

Dot's verified #692 residual: HQ ``saveSettings`` writes
``project_settings``, but the scheduler loader used to read only the
project manifest — a saved 1h cadence governed the sprint window yet
planning recurrence still materialized the next job at the manifest's
168h. Now ``load_scheduler_inputs`` fills
``ProjectInput.planning_cadence_hours`` from the same resolver the
window uses (``sprints/window.py:effective_cadence_hours``: saved
override → manifest → 168), so both readers always agree.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from minions.jobs import Job, JobKind, ritual_key
from minions.jobs.fake import FakeJobStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest
from minions.scheduled.scheduler import (
    SCHEDULER_SOURCE,
    ProjectInput,
    SchedulerInputs,
    effective_cadence,
    load_scheduler_inputs,
    materialize_jobs,
)
from minions.settings.model import ProjectSettings
from minions.settings.store import SettingsStore
from minions.sprints.window import effective_cadence_hours, sprint_window

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
CREATED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
H = timedelta(hours=1)


def _raw(**fields: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "name": "p",
        "description": "d",
        "source": {"kind": "github", "repo": "o/r", "default_branch": "main"},
        "weekly_budget_usd": 25,
        "monthly_budget_usd": 100,
        "owner": "o@o",
        "tenant_id": str(A),
        "planning_cadence_hours": 168,
    }
    raw.update(fields)
    return raw


# ---- the real loader, with a fake database ---------------------------------


class _Cursor:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows
        self._sql = ""

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self._sql = sql

    def fetchall(self) -> list[Any]:
        # Only the tenant_projects queries return rows; every count and
        # lookup the loader runs alongside it reads as empty. The startup
        # gate's read (beta-startup-lifecycle S-2) sees each project as
        # legacy, as every project onboarded before enrollment is.
        if "startup_mode" in self._sql:
            return [
                (r[0], r[1], "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10", "legacy", 1)
                for r in self._rows
            ]
        return list(self._rows) if "FROM tenant_projects" in self._sql else []


class _Conn:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def cursor(self) -> _Cursor:
        return _Cursor(self._rows)


def _load(
    monkeypatch: pytest.MonkeyPatch,
    store: Any,
    raw: dict[str, Any],
    created_at: datetime = CREATED,
) -> SchedulerInputs:
    rows = [(A, "p", created_at, raw)]
    monkeypatch.setattr("minions.db.connection.connect", lambda: _Conn(rows))
    return load_scheduler_inputs(settings_store=store)


def _saved_store(tmp_path: Path, hours: int) -> SettingsStore:
    store = SettingsStore(tmp_path / "s.json")
    store.save(
        str(A),
        "p",
        ProjectSettings(planning_cadence_hours=hours),
        by="o",
        expected_version=0,
        now=NOW,
    )
    return store


class _RawStore:
    """A settings store whose record carries a raw, unvalidated cadence
    (a value the settings model itself would refuse on save)."""

    def __init__(self, value: Any) -> None:
        self._value = value

    def get(self, tenant_id: str, project: str) -> Any:
        return SimpleNamespace(
            settings=SimpleNamespace(planning_cadence_hours=self._value), version=1
        )


class _RaisingStore:
    def get(self, tenant_id: str, project: str) -> Any:
        raise RuntimeError("settings store is down")


def _finish_planning(store: FakeJobStore, at: datetime) -> None:
    """Run the active planning job at ``at``, as the worker would."""
    (job,) = [
        j
        for j in store.all()
        if j.kind == JobKind.WEEKLY_PLANNING and j.project == "p" and j.is_active
    ]
    store.reschedule(job.id, at)
    claimed = store.claim_due(worker_id="w", now=at, limit=10)
    target = next(j for j in claimed if j.id == job.id)
    for other in claimed:
        if other.id != target.id:
            store.defer(other.id, other.run_at, reason="test")
    store.complete(target.id, now=at)


def _next_planning_run_at(store: FakeJobStore, inputs: SchedulerInputs, now: datetime) -> datetime:
    materialize_jobs(store, inputs, now)
    (planning,) = [
        j
        for j in store.all()
        if j.kind == JobKind.WEEKLY_PLANNING and j.project == "p" and j.is_active
    ]
    return planning.run_at


def _decision() -> Decision:
    return Decision(
        project="p",
        type=DecisionType.FEATURE,
        summary="Sprint proposal",
        rationale="r",
        proposer_role="manager",
        proposer_agent_id="manager@p",
        status=DecisionStatus.EXECUTED,
        sprint_number=1,
        tenant_id=str(A),
        created_at=CREATED,
        resolved_at=CREATED,
    )


# ---- Dot's case: saved 1h vs manifest 168h -----------------------------------


def test_saved_1h_governs_both_the_window_and_recurrence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    raw = _raw(planning_cadence_hours=168)
    inputs = _load(monkeypatch, _saved_store(tmp_path, 1), raw)

    (project,) = inputs.projects
    assert project.planning_cadence_hours == 1
    # Scrum is a separate ritual cadence: the resolver does not touch it.
    assert project.scrum_cadence_hours == 168

    # The window resolves the same 1h through the same resolver.
    manifest = Manifest.model_validate(raw)
    hours = effective_cadence_hours(manifest, settings=ProjectSettings(planning_cadence_hours=1))
    assert hours == 1
    window = sprint_window(_decision(), hours)
    assert window.end - window.start == H

    # And planning recurrence materializes at +1h, not the manifest's +168h.
    store = FakeJobStore()
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=NOW))
    _finish_planning(store, NOW)
    assert _next_planning_run_at(store, inputs, NOW) == NOW + H


def test_no_saved_override_the_manifest_governs_both_readers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    raw = _raw(planning_cadence_hours=120)
    inputs = _load(monkeypatch, SettingsStore(tmp_path / "s.json"), raw)

    (project,) = inputs.projects
    assert project.planning_cadence_hours == 120
    assert effective_cadence_hours(Manifest.model_validate(raw)) == 120

    store = FakeJobStore()
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=NOW))
    _finish_planning(store, NOW)
    assert _next_planning_run_at(store, inputs, NOW) == NOW + timedelta(hours=120)


def test_neither_saved_nor_manifest_both_readers_get_168(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    raw = _raw()
    del raw["planning_cadence_hours"]
    inputs = _load(monkeypatch, SettingsStore(tmp_path / "s.json"), raw)

    (project,) = inputs.projects
    assert project.planning_cadence_hours == 168
    assert effective_cadence_hours(raw) == 168
    assert effective_cadence_hours(None) == 168


# ---- invalid and unreadable saved values fall through -------------------------


@pytest.mark.parametrize("bad", [0, -5, "abc", 9999, 72.5, None])
def test_an_invalid_saved_cadence_falls_through_to_the_manifest(
    monkeypatch: pytest.MonkeyPatch, bad: Any
) -> None:
    raw = _raw(planning_cadence_hours=120)
    inputs = _load(monkeypatch, _RawStore(bad), raw)

    (project,) = inputs.projects
    assert project.planning_cadence_hours == 120
    # The resolver itself never raises on a bad value at any step.
    settings = SimpleNamespace(planning_cadence_hours=bad)
    assert effective_cadence_hours(raw, settings=settings) == 120
    assert effective_cadence_hours(raw, settings_override=bad) == 120


def test_unreadable_settings_read_as_no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _raw(planning_cadence_hours=120)
    inputs = _load(monkeypatch, _RaisingStore(), raw)

    (project,) = inputs.projects
    assert project.planning_cadence_hours == 120


def test_a_saved_record_with_no_cadence_is_no_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "s.json")
    store.save(str(A), "p", ProjectSettings(), by="o", expected_version=0, now=NOW)
    inputs = _load(monkeypatch, store, _raw(planning_cadence_hours=120))

    (project,) = inputs.projects
    assert project.planning_cadence_hours == 120


# ---- a changed resolution reschedules untouched jobs only ---------------------


def test_a_saved_cadence_change_reschedules_the_untouched_pending_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "s.json")
    raw = _raw(planning_cadence_hours=168)
    jobs = FakeJobStore()
    last = NOW - timedelta(minutes=10)
    jobs.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=last))
    _finish_planning(jobs, last)

    # A project inside the dossier backstop's grace hour, so no analysis
    # job is materialized between the two passes and gates the second.
    recent = NOW - timedelta(minutes=30)
    before = _load(monkeypatch, store, raw, created_at=recent)
    assert _next_planning_run_at(jobs, before, NOW) == last + timedelta(hours=168)

    # The owner saves a 1h cadence in HQ; the next materialize pass moves
    # the untouched scheduler-owned job through the existing _ensure /
    # reschedule_untouched path — no new rescheduler.
    store.save(
        str(A), "p", ProjectSettings(planning_cadence_hours=1), by="o", expected_version=0, now=NOW
    )
    after = _load(monkeypatch, store, raw, created_at=recent)
    report = materialize_jobs(jobs, after, NOW)

    (planning,) = [
        j
        for j in jobs.all()
        if j.kind == JobKind.WEEKLY_PLANNING and j.project == "p" and j.is_active
    ]
    assert planning.run_at == last + H
    assert report.count("rescheduled") == 1


def test_a_touched_pending_job_is_not_moved_by_a_cadence_change() -> None:
    jobs = FakeJobStore()
    future = NOW + timedelta(hours=168)
    jobs.enqueue(
        Job(
            tenant_id=A,
            project="p",
            kind=JobKind.WEEKLY_PLANNING,
            run_at=future,
            dedupe_key=ritual_key(A, "p", JobKind.WEEKLY_PLANNING),
            payload={"source": SCHEDULER_SOURCE},
            attempts=1,  # touched: an attempt already ran on this job
        )
    )
    project = ProjectInput(tenant_id=A, project="p", created_at=CREATED, planning_cadence_hours=1)
    report = materialize_jobs(jobs, SchedulerInputs(projects=[project]), NOW)

    (planning,) = [
        j
        for j in jobs.all()
        if j.kind == JobKind.WEEKLY_PLANNING and j.project == "p" and j.is_active
    ]
    assert planning.run_at == future
    assert report.count("rescheduled") == 0


def test_a_running_job_is_not_moved_by_a_cadence_change() -> None:
    jobs = FakeJobStore()
    jobs.enqueue(
        Job(
            tenant_id=A,
            project="p",
            kind=JobKind.WEEKLY_PLANNING,
            run_at=NOW,
            dedupe_key=ritual_key(A, "p", JobKind.WEEKLY_PLANNING),
            payload={"source": SCHEDULER_SOURCE},
        )
    )
    (claimed,) = jobs.claim_due(worker_id="w", now=NOW)
    project = ProjectInput(tenant_id=A, project="p", created_at=CREATED, planning_cadence_hours=1)
    materialize_jobs(jobs, SchedulerInputs(projects=[project]), NOW)

    current = jobs.get(claimed.id)
    assert current is not None and current.run_at == NOW


# ---- the launch override still applies after resolution ------------------------


def test_a_shorter_owner_cadence_beats_the_launch_gap() -> None:
    resolved = ProjectInput(tenant_id=A, project="p", created_at=CREATED, planning_cadence_hours=1)
    assert effective_cadence(resolved) == (1, 168)

    in_launch = ProjectInput(
        tenant_id=A,
        project="p",
        created_at=CREATED,
        planning_cadence_hours=1,
        launch_counted=1,
    )
    # D-B2 as amended Dec 27: the launch gap applies unless the owner's
    # resolved cadence is shorter. A saved 1h wins over launch's 24h.
    assert effective_cadence(in_launch) == (1, 24)

    store = FakeJobStore()
    store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.WEEKLY_PLANNING, run_at=NOW))
    _finish_planning(store, NOW)
    assert _next_planning_run_at(
        store, SchedulerInputs(projects=[in_launch]), NOW
    ) == NOW + timedelta(hours=1)

    # With no cadence set the resolver gives 168 and the launch gap stands.
    unset = ProjectInput(tenant_id=A, project="p", created_at=CREATED, launch_counted=2)
    assert effective_cadence(unset) == (48, 24)
