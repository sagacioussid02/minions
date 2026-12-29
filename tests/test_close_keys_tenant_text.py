"""Close and planning-release keys match across uuid and text tenant columns.

``decisions.tenant_id`` is uuid; the close tables keep it as text. Keyed
raw, a UUID never equals its string, so on Dec 27 no sprint read as
closed (grace visits reran hourly) and no planning release matched
(go-tally, ts-tally and hello-minions stopped planning)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from minions.scheduled.scheduler import (
    close_dues,
    close_releases_planning,
    closed_close_sprints,
    sprint_key,
)

T = uuid4()
D = str(uuid4())
START = datetime(2026, 12, 26, 17, 36, tzinfo=UTC)


def _close_row() -> tuple[object, ...]:
    end = START + timedelta(hours=1)
    # From decisions: the tenant comes back as a UUID.
    return (T, "go-tally", D, START, START, START.isoformat(), end.isoformat())


def test_a_sprint_closed_in_the_text_tables_is_not_visited_again() -> None:
    # From sprint_close_terminal / sprint_close_receipts: text.
    terminal = [(str(T), "go-tally", D, "floor")]
    leads = {(str(T), "go-tally", D): "evaluated"}
    closed = closed_close_sprints(terminal, leads)
    dues = close_dues(
        [_close_row()], closed_sprints=closed, finished_keys=set(), cadence_by_project={}
    )
    assert dues == {}


def test_an_open_sprint_is_still_visited() -> None:
    terminal = [(str(T), "go-tally", D, "floor")]
    leads = {(str(T), "go-tally", D): "failed"}
    closed = closed_close_sprints(terminal, leads)
    dues = close_dues(
        [_close_row()], closed_sprints=closed, finished_keys=set(), cadence_by_project={}
    )
    assert sorted(d.visit for d in dues[(T, "go-tally")]) == ["end", "grace", "midpoint"]


def test_sprint_key_is_the_same_for_a_uuid_and_its_text() -> None:
    assert sprint_key(T, "go-tally", D) == sprint_key(str(T), "go-tally", D)


def test_a_floor_receipt_with_audit_and_lead_releases_planning() -> None:
    payload = {"kind": "floor", "releases_planning": True}
    assert close_releases_planning(payload, audited=True, lead_satisfied=True)
    assert close_releases_planning(json.dumps(payload), audited=True, lead_satisfied=True)


def test_anything_missing_releases_nothing() -> None:
    payload = {"kind": "floor", "releases_planning": True}
    assert not close_releases_planning(payload, audited=False, lead_satisfied=True)
    assert not close_releases_planning(payload, audited=True, lead_satisfied=False)
    assert not close_releases_planning(None, audited=True, lead_satisfied=True)
    assert not close_releases_planning(
        {"kind": "unverified", "releases_planning": True}, audited=True, lead_satisfied=True
    )
