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
