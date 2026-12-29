"""A close visit whose job finished is not scheduled again (Dec 26 flood)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from minions.jobs.models import sprint_close_key
from minions.scheduled.scheduler import close_dues

T = uuid4()
D = str(uuid4())
START = datetime(2026, 12, 26, 20, 0, tzinfo=UTC)


def _row(decision_id: str = D) -> tuple[object, ...]:
    end = START + timedelta(hours=1)
    return (T, "go-tally", decision_id, START, START, START.isoformat(), end.isoformat())


def test_every_visit_is_due_when_none_has_run() -> None:
    dues = close_dues([_row()], closed_sprints=set(), finished_keys=set(), cadence_by_project={})
    assert sorted(d.visit for d in dues[(T, "go-tally")]) == ["end", "grace", "midpoint"]


def test_a_finished_visit_is_not_due_again() -> None:
    finished = {
        sprint_close_key(T, "go-tally", D, "midpoint"),
        sprint_close_key(T, "go-tally", D, "end"),
    }
    dues = close_dues([_row()], closed_sprints=set(), finished_keys=finished, cadence_by_project={})
    assert [d.visit for d in dues[(T, "go-tally")]] == ["grace"]


def test_a_finished_visit_of_another_sprint_does_not_hide_this_one() -> None:
    other = str(uuid4())
    finished = {sprint_close_key(T, "go-tally", other, v) for v in ("midpoint", "end", "grace")}
    dues = close_dues([_row()], closed_sprints=set(), finished_keys=finished, cadence_by_project={})
    assert len(dues[(T, "go-tally")]) == 3


def test_a_terminally_closed_sprint_has_no_visits() -> None:
    dues = close_dues(
        [_row()],
        closed_sprints={(T, "go-tally", D)},
        finished_keys=set(),
        cadence_by_project={},
    )
    assert dues == {}


def test_the_job_key_matches_the_key_finished_visits_are_checked_against() -> None:
    # AaaG's manifest name differs from its row name (aaag): the job's
    # dedupe key must use the decision's project, as close_dues does.
    from minions.jobs.fake import FakeJobStore
    from minions.jobs.models import JobKind
    from minions.scheduled.scheduler import ProjectInput, SchedulerInputs, materialize_jobs

    row = (T, "AaaG", D, START, START, START.isoformat(), (START + timedelta(hours=1)).isoformat())
    dues = close_dues([row], closed_sprints=set(), finished_keys=set(), cadence_by_project={})
    store = FakeJobStore()
    inputs = SchedulerInputs(
        projects=[
            ProjectInput(
                tenant_id=T, project="aaag", created_at=START, close_due=tuple(dues[(T, "AaaG")])
            )
        ]
    )
    materialize_jobs(store, inputs, START)
    keys = {j.dedupe_key for j in store.all() if j.kind == JobKind.SPRINT_CLOSE}
    assert keys == {sprint_close_key(T, "AaaG", D, v) for v in ("midpoint", "end", "grace")}


def test_a_grace_visit_is_retried_hourly_while_the_sprint_stays_open() -> None:
    from minions.scheduled.scheduler import finished_close_keys

    now = START + timedelta(hours=5)
    grace = sprint_close_key(T, "go-tally", D, "grace")
    end = sprint_close_key(T, "go-tally", D, "end")
    old = now - timedelta(hours=2)
    recent = now - timedelta(minutes=20)
    assert finished_close_keys([(grace, old), (end, old)], now) == {end}
    assert finished_close_keys([(grace, recent), (end, old)], now) == {grace, end}
    # So close_dues offers only the grace visit again, for an open sprint.
    dues = close_dues(
        [_row()],
        closed_sprints=set(),
        finished_keys=finished_close_keys([(grace, old), (end, old)], now)
        | {sprint_close_key(T, "go-tally", D, "midpoint")},
        cadence_by_project={},
    )
    assert [d.visit for d in dues[(T, "go-tally")]] == ["grace"]
