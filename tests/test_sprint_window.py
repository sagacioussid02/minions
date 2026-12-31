"""Sprint timebox: the derived window and window-aware closing
(delivery-floor task 1, design D1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from minions.launch import close as launch_close
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest
from minions.models.task import Task
from minions.runs.store import RunStore
from minions.sprint_audit.close import approved_by_owner, audit_closed_sprints, closed_by
from minions.sprint_audit.store import SprintAuditStore
from minions.sprints.window import (
    DEFAULT_CADENCE_HOURS,
    SprintWindow,
    effective_cadence_hours,
    sprint_window,
)

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
TENANT = "11111111-1111-1111-1111-111111111111"


def _decision(**overrides: Any) -> Decision:
    fields: dict[str, Any] = {
        "project": "demo",
        "type": DecisionType.FEATURE,
        "summary": "Sprint proposal",
        "rationale": "r",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@demo",
        "status": DecisionStatus.EXECUTED,
        "sprint_number": 1,
        "tenant_id": TENANT,
        "created_at": T0,
        "resolved_at": T0 + timedelta(hours=2),
    }
    fields.update(overrides)
    return Decision(**fields)


def _task(
    d: Decision, title: str, *, status: str = "queued", pr: int | None = None, **payload: Any
) -> Task:
    return Task(
        decision_id=d.id,
        project=d.project,
        sprint_number=d.sprint_number,
        category="feature",
        title=title,
        description=title,
        owner_role="engineer",
        owner_agent_id="engineer@demo",
        status=status,  # type: ignore[arg-type]
        pr_number=pr,
        payload=dict(payload),
    )


def _never(_t: Task) -> bool | None:
    return None


def _manifest(cadence: int | None) -> Manifest:
    manifest = Manifest(
        name="demo",
        description="d",
        owner="o@example.com",
        source={"kind": "github", "repo": "acme/demo"},  # type: ignore[arg-type]
        weekly_budget_usd=10,
        monthly_budget_usd=40,
        tenant_id=TENANT,
    )
    if cadence is None:
        return manifest.model_copy(update={"planning_cadence_hours": None})
    return manifest.model_copy(update={"planning_cadence_hours": cadence})


# --- the window resolver ---------------------------------------------------


def test_window_starts_at_the_approval_timestamp() -> None:
    window = sprint_window(_decision(), 168)
    assert window.start == T0 + timedelta(hours=2)  # resolved_at, not created_at
    assert window.end == window.start + timedelta(hours=168)


def test_window_falls_back_to_created_at_without_an_approval_timestamp() -> None:
    window = sprint_window(_decision(resolved_at=None), 24)
    assert window.start == T0
    assert window.end == T0 + timedelta(hours=24)


def test_window_open_until_its_end() -> None:
    window = SprintWindow(start=T0, end=T0 + timedelta(hours=10))
    assert window.is_open(T0 + timedelta(hours=9, minutes=59))
    assert not window.is_open(T0 + timedelta(hours=10))
    assert window.has_ended(T0 + timedelta(hours=10))


def test_effective_cadence_from_manifest() -> None:
    assert effective_cadence_hours(_manifest(120)) == 120


def test_effective_cadence_defaults_to_168() -> None:
    assert effective_cadence_hours(None) == DEFAULT_CADENCE_HOURS == 168
    assert effective_cadence_hours(_manifest(None)) == 168


def test_effective_cadence_settings_override_wins() -> None:
    # Task 8 wires the HQ setting into this parameter; task 1 passes None.
    assert effective_cadence_hours(_manifest(120), settings_override=72) == 72
    assert effective_cadence_hours(None, settings_override=72) == 72


# --- is_closable with a window ----------------------------------------------


def test_blocked_inside_the_window_is_not_closable() -> None:
    d = _decision()
    tasks = [_task(d, "a", status="blocked"), _task(d, "b", status="done")]
    assert launch_close.is_closable(tasks, _never, window_open=True) is False


def test_blocked_after_the_window_is_closable() -> None:
    d = _decision()
    tasks = [_task(d, "a", status="blocked"), _task(d, "b", status="in_progress")]
    assert launch_close.is_closable(tasks, _never, window_open=False) is True
    # ...but an empty sprint never closes, window or not.
    assert launch_close.is_closable([], _never, window_open=False) is False


def test_all_landed_is_closable_inside_the_window() -> None:
    d = _decision()
    tasks = [
        _task(d, "a", status="done"),
        _task(d, "b", status="cancelled"),
        _task(d, "c", status="review", pr=7),
    ]
    assert launch_close.is_closable(tasks, lambda t: True, window_open=True) is True
    # An unmerged review PR has not landed.
    assert launch_close.is_closable(tasks, _never, window_open=True) is False


def test_superseded_task_counts_as_ended_inside_the_window() -> None:
    d = _decision()
    replacement = _task(d, "smaller", status="done")
    superseded = _task(d, "big", status="blocked", replanned_by=str(replacement.id))
    assert launch_close.is_closable([superseded, replacement], _never, window_open=True) is True


def test_legacy_callers_without_a_window_are_unchanged() -> None:
    d = _decision()
    blocked = [_task(d, "a", status="blocked")]
    open_work = [_task(d, "a", status="in_progress")]
    superseded_open = [_task(d, "a", status="in_progress", replanned_by="some-task-id")]
    assert launch_close.is_closable(blocked, _never) is True  # blocked ended a sprint, as before
    assert launch_close.is_closable(open_work, _never) is False
    assert launch_close.is_closable(superseded_open, _never) is False


# --- closed_by ---------------------------------------------------------------


def test_closed_by_blocked_after_window_is_window_ended() -> None:
    d = _decision()
    tasks = [_task(d, "a", status="blocked")]
    assert closed_by(tasks, _never, False, window_open=False) == "window_ended"
    assert closed_by(tasks, _never, False, window_open=True) is None


def test_closed_by_prefers_the_earlier_reasons_over_window_ended() -> None:
    d = _decision()
    landed = [_task(d, "a", status="done")]
    blocked = [_task(d, "a", status="blocked")]
    assert closed_by(landed, _never, False, window_open=False) == "all_tasks_ended"
    assert closed_by(blocked, _never, True, window_open=False) == "next_plan_approved"


def test_closed_by_inside_the_window_all_landed() -> None:
    d = _decision()
    tasks = [_task(d, "a", status="done"), _task(d, "b", status="review", pr=3)]
    assert closed_by(tasks, lambda t: True, False, window_open=True) == "all_tasks_ended"


def test_closed_by_legacy_reasons_unchanged() -> None:
    d = _decision()
    blocked = [_task(d, "a", status="blocked")]
    open_work = [_task(d, "a", status="queued")]
    assert closed_by(blocked, _never, False) == "all_tasks_ended"
    assert closed_by(open_work, _never, False) is None
    assert closed_by(open_work, _never, True) == "next_plan_approved"


# --- next_plan_approved early close: owner only while the window is open ----


def test_closed_by_next_plan_owner_approved_closes_inside_the_window() -> None:
    d = _decision()
    open_work = [_task(d, "a", status="in_progress")]
    assert (
        closed_by(open_work, _never, True, window_open=True, later_plan_approved_by_owner=True)
        == "next_plan_approved"
    )


def test_closed_by_next_plan_not_owner_approved_stays_open_inside_the_window() -> None:
    d = _decision()
    open_work = [_task(d, "a", status="in_progress")]
    # A later plan approved by the PO / autopilot (not the owner) does not
    # cut this sprint's window short.
    assert (
        closed_by(open_work, _never, True, window_open=True, later_plan_approved_by_owner=False)
        is None
    )
    # The default (no owner approval recorded) is likewise not an early close.
    assert closed_by(open_work, _never, True, window_open=True) is None


def test_closed_by_next_plan_approver_irrelevant_once_the_window_ended() -> None:
    d = _decision()
    blocked = [_task(d, "a", status="blocked")]
    # Window-ended closing is unchanged: next_plan_approved still wins over
    # window_ended whoever approved the later plan.
    assert (
        closed_by(blocked, _never, True, window_open=False, later_plan_approved_by_owner=False)
        == "next_plan_approved"
    )
    assert (
        closed_by(blocked, _never, True, window_open=False, later_plan_approved_by_owner=True)
        == "next_plan_approved"
    )


def test_approved_by_owner_reads_the_recorded_attribution() -> None:
    # The owner's own approval path (operator CLI / HQ) records no crew marker.
    assert approved_by_owner(_decision()) is True
    assert approved_by_owner(_decision(resolved_reason="looks good, ship it")) is True
    # An explicit approver stamp decides outright: operator/owner only.
    assert approved_by_owner(_decision(**{"approved_by": "operator"})) is True
    assert approved_by_owner(_decision(**{"approved_by": "product_owner"})) is False
    assert approved_by_owner(_decision(**{"answered_by": "autopilot"})) is False
    # Crew / autopilot approvals stamp a machinery reason, never the owner's.
    assert approved_by_owner(_decision(resolved_reason="auto-approved by PR review loop")) is False
    assert (
        approved_by_owner(
            _decision(resolved_reason="started by the crew: low-risk, checkable work (crew:auto)")
        )
        is False
    )
    assert approved_by_owner(_decision(resolved_reason="autonomous: low-risk conflict")) is False


# --- close_if_done with a window ---------------------------------------------


def test_close_summary_waits_for_the_window_when_blocked() -> None:
    d = _decision()
    tasks = [_task(d, "a", status="blocked")]
    written: list[Any] = []
    inside = launch_close.close_if_done(
        d, tasks, _never, window_open=True, write=written.append, read=lambda: []
    )
    assert inside is None and written == []
    after = launch_close.close_if_done(
        d, tasks, _never, window_open=False, write=written.append, read=lambda: []
    )
    assert after is not None and len(written) == 1


# --- the audit sweep with a window --------------------------------------------


class _GH:
    def get_pull_request(self, n: int) -> Any:
        return SimpleNamespace(merged=False)

    def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return []


@pytest.fixture(autouse=True)
def _runs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RunStore:
    store = RunStore(tmp_path / "runs.json")
    monkeypatch.setattr("minions.runs.api._default_store", lambda: store)
    return store


def test_audit_closes_a_blocked_sprint_once_its_window_ends(tmp_path: Path) -> None:
    d = _decision()
    tasks = [_task(d, "a", status="blocked")]
    audits = SprintAuditStore(tmp_path / "a.json")
    ended = SprintWindow(start=T0, end=T0 + timedelta(hours=1))  # long past
    out = audit_closed_sprints(
        decisions=[d],
        tasks_for=lambda _d: tasks,
        github_for=lambda _d: _GH(),
        audit_store=audits,
        window_for=lambda _d: ended,
    )
    assert [a.closed_by for a in out] == ["window_ended"]


def test_audit_leaves_a_blocked_sprint_open_inside_its_window(tmp_path: Path) -> None:
    d = _decision()
    tasks = [_task(d, "a", status="blocked")]
    audits = SprintAuditStore(tmp_path / "a.json")
    open_window = SprintWindow(
        start=datetime.now(tz=UTC), end=datetime.now(tz=UTC) + timedelta(hours=10)
    )
    out = audit_closed_sprints(
        decisions=[d],
        tasks_for=lambda _d: tasks,
        github_for=lambda _d: _GH(),
        audit_store=audits,
        window_for=lambda _d: open_window,
    )
    assert out == []


def _open_window() -> SprintWindow:
    now = datetime.now(tz=UTC)
    return SprintWindow(start=now, end=now + timedelta(hours=10))


def _next_plan_sweep(tmp_path: Path, later: Decision) -> list[Any]:
    """Sprint 1 (work still running) + a later approved sprint-2 plan, both
    inside their windows; returns the audits written."""
    d1 = _decision()
    tasks = {
        d1.id: [_task(d1, "a", status="in_progress")],
        later.id: [_task(later, "b", status="queued")],
    }
    return audit_closed_sprints(
        decisions=[d1, later],
        tasks_for=lambda d: tasks[d.id],
        github_for=lambda _d: _GH(),
        audit_store=SprintAuditStore(tmp_path / "a.json"),
        window_for=lambda _d: _open_window(),
    )


def test_audit_owner_approved_next_plan_closes_inside_the_window(tmp_path: Path) -> None:
    later = _decision(sprint_number=2)  # owner approval path: no crew marker
    out = _next_plan_sweep(tmp_path, later)
    assert [(a.sprint_number, a.closed_by) for a in out] == [(1, "next_plan_approved")]


def test_audit_autopilot_approved_next_plan_does_not_close_inside_the_window(
    tmp_path: Path,
) -> None:
    later = _decision(sprint_number=2, resolved_reason="auto-approved by PR review loop")
    assert _next_plan_sweep(tmp_path, later) == []


def test_audit_po_approved_next_plan_does_not_close_inside_the_window(tmp_path: Path) -> None:
    later = _decision(sprint_number=2, **{"approved_by": "product_owner"})
    assert _next_plan_sweep(tmp_path, later) == []


# --- PR-E (a): an empty sprint past its window closes missed ------------------


def test_closed_by_an_empty_sprint_past_its_window_is_window_ended() -> None:
    assert closed_by([], _never, False, window_open=False) == "window_ended"
    assert closed_by([], _never, False, window_open=True) is None


def test_a_never_queued_sprint_closes_missed_with_its_expected_orders(tmp_path: Path) -> None:
    from minions.models.sprint_plan import PlanItem, StructuredSprintPlan

    plan = StructuredSprintPlan(
        goal="g",
        features=[PlanItem(title="Add FormatMoney"), PlanItem(title="Document it")],
    )
    d = _decision(structured_plan=plan)
    d.__pydantic_extra__ = {
        **(d.__pydantic_extra__ or {}),
        "last_dispatch_skip": {"code": "tasks_not_queued", "reason": "r", "at": "x"},
    }
    audits = SprintAuditStore(tmp_path / "a.json")
    ended = SprintWindow(start=T0, end=T0 + timedelta(hours=1))
    out = audit_closed_sprints(
        decisions=[d],
        tasks_for=lambda _d: [],
        github_for=lambda _d: _GH(),
        audit_store=audits,
        window_for=lambda _d: ended,
    )
    assert len(out) == 1
    row = out[0]
    assert row.closed_by == "window_ended"
    assert row.verdict == "invalid"  # never a green verdict
    assert row.prs == []  # zero tasks invented
    first = row.reasons[0]
    assert first["code"] == "none_dispatched"
    assert "Add FormatMoney" in first["text"] and "Document it" in first["text"]
    assert "tasks_not_queued" in first["text"]
