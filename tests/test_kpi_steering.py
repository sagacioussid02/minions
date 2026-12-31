"""KPI steering (delivery-floor-owner-feedback task 6, design D7)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from minions.crews.planning import _sprint_context_block
from minions.kpis.model import KpiDef, KpiValue
from minions.kpis.steering import (
    compute_statuses,
    kpi_changes,
    kpi_context_block,
    kpi_statuses_for,
    kpi_violations,
)
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.models.task import Task
from minions.runs.store import RunStore
from minions.sprint_audit.close import audit_closed_sprints
from minions.sprint_audit.store import SprintAuditStore

T = "11111111-1111-1111-1111-111111111111"
DAY = date(2026, 12, 10)


def _def(key: str, good: str, target: float | None, **kw: Any) -> KpiDef:
    return KpiDef(tenant_id=T, project="demo", key=key, label=key, unit="%", good=good, target=target, **kw)  # type: ignore[arg-type]  # fmt: skip


def _val(key: str, day: date, value: float | None) -> KpiValue:
    return KpiValue(tenant_id=T, project="demo", key=key, day=day, value=value)


# --- statuses ---------------------------------------------------------------


def test_off_target_both_directions_and_on_target() -> None:
    defs = [
        _def("ci_pass_rate", "up", 90.0),  # 80 < 90: off
        _def("rework_rate", "down", 20.0),  # 35 > 20: off
        _def("ci_duration", "down", 10.0),  # 10 == target: on
        _def("changes_with_tests", "up", 50.0),  # 60 >= 50: on
    ]
    values = [
        _val("ci_pass_rate", DAY, 80.0),
        _val("rework_rate", DAY, 35.0),
        _val("ci_duration", DAY, 10.0),
        _val("changes_with_tests", DAY, 60.0),
    ]
    got = {s.key: s.status for s in compute_statuses(defs, values)}
    assert got == {
        "ci_pass_rate": "off_target",
        "rework_rate": "off_target",
        "ci_duration": "on_target",
        "changes_with_tests": "on_target",
    }


def test_latest_value_wins() -> None:
    defs = [_def("rework_rate", "down", 20.0)]
    values = [_val("rework_rate", DAY, 35.0), _val("rework_rate", DAY + timedelta(days=2), 15.0)]
    [s] = compute_statuses(defs, values)
    assert s.status == "on_target" and s.current == 15.0


def test_unmeasured_is_never_off_target() -> None:
    defs = [_def("defect_rate", "down", 1.0), _def("red_merges", "down", 0.0)]
    # no rows at all for defect_rate; latest row measured-as-None for red_merges
    values = [
        _val(
            "red_merges",
            DAY,
            None,
        ),
        _val("red_merges", DAY - timedelta(days=1), 9.0),
    ]
    got = {s.key: (s.status, s.current) for s in compute_statuses(defs, values)}
    assert got == {"defect_rate": ("unmeasured", None), "red_merges": ("unmeasured", None)}


def test_no_target_and_inactive_defs_are_excluded() -> None:
    defs = [
        _def("ci_pass_rate", "up", None),
        _def("rework_rate", "down", 20.0, active=False),
        _def("ci_duration", "down", 10.0),
    ]
    values = [_val("ci_duration", DAY, 5.0), _val("ci_pass_rate", DAY, 1.0)]
    assert [s.key for s in compute_statuses(defs, values)] == ["ci_duration"]


def test_context_block_marks_status_and_unmeasured() -> None:
    statuses = compute_statuses(
        [_def("rework_rate", "down", 20.0), _def("defect_rate", "down", 1.0)],
        [_val("rework_rate", DAY, 35.0)],
    )
    block = kpi_context_block(statuses)
    assert "rework_rate" in block and "35" in block and "20" in block and "OFF TARGET" in block
    assert "defect_rate" in block and "UNMEASURED" in block
    assert kpi_context_block([]) == ""
    ctx = _sprint_context_block(3, kpi_note=block)
    assert "## KPI targets" in ctx and "OFF TARGET" in ctx


def test_statuses_for_store_never_raises(tmp_path: Path) -> None:
    from minions.kpis.store import KpiStore

    store = KpiStore(tmp_path / "k.json")
    store.ensure_defs([_def("rework_rate", "down", 20.0)])
    store.save_values([_val("rework_rate", DAY, 35.0)])
    [s] = kpi_statuses_for(store, T, "demo")
    assert s.status == "off_target"
    assert kpi_statuses_for(None, T, "demo") == []
    assert kpi_statuses_for(store, None, "demo") == []
    assert kpi_statuses_for(object(), T, "demo") == []


# --- PlanItem.kpi parsing ---------------------------------------------------


def test_plan_item_kpi_parsing() -> None:
    assert PlanItem(title="x", kpi="rework_rate").kpi == "rework_rate"
    assert PlanItem(title="x", kpi="  ci_pass_rate ").kpi == "ci_pass_rate"
    assert PlanItem(title="x", kpi="none").kpi is None
    assert PlanItem(title="x", kpi="None").kpi is None
    assert PlanItem(title="x", kpi="").kpi is None
    assert PlanItem(title="x", kpi=123).kpi is None  # type: ignore[arg-type]
    assert PlanItem(title="x", kpi={"key": "rework_rate"}).kpi is None  # type: ignore[arg-type]
    assert PlanItem(title="x").kpi is None
    plan = StructuredSprintPlan.model_validate_json(
        '{"goal": "g", "features": [{"title": "x", "kpi": "rework_rate"}]}'
    )
    assert plan.features[0].kpi == "rework_rate"
    assert "_kpi_: rework_rate" in plan.render_markdown()


# --- plan rule ----------------------------------------------------------------


def _plan(*items: PlanItem) -> StructuredSprintPlan:
    return StructuredSprintPlan(goal="g", features=list(items))


def test_violation_when_off_target_kpi_unnamed_and_pass_when_named() -> None:
    statuses = compute_statuses(
        [_def("rework_rate", "down", 20.0), _def("ci_pass_rate", "up", 90.0)],
        [_val("rework_rate", DAY, 35.0), _val("ci_pass_rate", DAY, 95.0)],
    )
    violations = kpi_violations(_plan(PlanItem(title="unrelated")), statuses)
    assert len(violations) == 1 and "rework_rate" in violations[0]
    assert kpi_violations(_plan(PlanItem(title="fix rework", kpi="rework_rate")), statuses) == []
    # a subtask naming it also satisfies the rule
    parent = PlanItem(title="parent", subtasks=[PlanItem(title="sub", kpi="rework_rate")])
    assert kpi_violations(_plan(parent), statuses) == []
    # on-target and unmeasured KPIs require nothing
    ok = compute_statuses([_def("defect_rate", "down", 1.0)], [])
    assert kpi_violations(_plan(PlanItem(title="x")), ok) == []


# --- close report -------------------------------------------------------------

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
CODE = [{"filename": "src/a.py", "additions": 40, "deletions": 2, "patch": "@@\n+x"}]


def test_kpi_changes_start_is_last_day_at_or_before_window_start() -> None:
    values = [
        _val("rework_rate", date(2026, 12, 1), 40.0),
        _val("rework_rate", date(2026, 12, 9), 35.0),  # <= start: the start value
        _val("rework_rate", date(2026, 12, 16), 25.0),  # latest
        _val("ci_pass_rate", date(2026, 12, 16), 91.0),
    ]
    [row] = kpi_changes(["rework_rate"], values, date(2026, 12, 10))
    assert row == {
        "kpi": "rework_rate",
        "start": 35.0,
        "start_day": "2026-12-09",
        "latest": 25.0,
        "latest_day": "2026-12-16",
    }
    # a KPI with no values records None on both sides, never zero
    [empty] = kpi_changes(["defect_rate"], values, date(2026, 12, 10))
    assert empty["start"] is None and empty["latest"] is None


def _decision() -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project="demo", title="Sprint 3", summary="s",
        rationale="r", risk="low", status=DecisionStatus.EXECUTED, sprint_number=3,
        tenant_id=T, proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=NOW, resolved_at=NOW,
    )  # fmt: skip


def _task(d: Decision, pr: int | None, payload: dict[str, Any] | None = None) -> Task:
    return Task(
        decision_id=d.id, project=d.project, category="feature", title="t",
        description="d", owner_role="engineer", status="done", pr_number=pr,
        payload=payload or {},
    )  # fmt: skip


class _GH:
    def get_pull_request(self, n: int) -> Any:
        return SimpleNamespace(merged=True)

    def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return CODE


@pytest.fixture(autouse=True)
def _runs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RunStore:
    store = RunStore(tmp_path / "runs.json")
    monkeypatch.setattr("minions.runs.api._default_store", lambda: store)
    return store


def test_close_report_carries_start_latest_only_for_shipped_named_kpis(tmp_path: Path) -> None:
    d = _decision()
    d.resolved_at = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)  # window start
    shipped = _task(d, 7, {"kpi": "rework_rate"})
    unshipped = _task(d, 8, {"kpi": "ci_pass_rate"})
    unshipped.status = "blocked"  # type: ignore[assignment]
    # its PR did not merge
    values = [
        _val("rework_rate", date(2026, 12, 9), 35.0),
        _val("rework_rate", date(2026, 12, 16), 25.0),
        _val("ci_pass_rate", date(2026, 12, 16), 91.0),
    ]

    class GH(_GH):
        def get_pull_request(self, n: int) -> Any:
            return SimpleNamespace(merged=(n == 7))

    out = audit_closed_sprints(
        decisions=[d],
        tasks_for=lambda _d: [shipped, unshipped],
        github_for=lambda _d: GH(),
        audit_store=SprintAuditStore(tmp_path / "a.json"),
        kpi_values_for=lambda _d: values,
    )
    assert len(out) == 1
    assert out[0].kpi_changes == [
        {
            "kpi": "rework_rate",
            "start": 35.0,
            "start_day": "2026-12-09",
            "latest": 25.0,
            "latest_day": "2026-12-16",
        }
    ]


def test_close_report_empty_without_kpi_reader_or_named_kpis(tmp_path: Path) -> None:
    d = _decision()
    out = audit_closed_sprints(
        decisions=[d],
        tasks_for=lambda _d: [_task(d, 7)],
        github_for=lambda _d: _GH(),
        audit_store=SprintAuditStore(tmp_path / "a.json"),
    )
    assert out[0].kpi_changes == []


def test_refinement_stamps_kpi_onto_task_payload() -> None:
    import tempfile

    from minions.crews.refinement import refine_decision
    from minions.tasks.store import TaskStore

    d = _decision()
    d.structured_plan = StructuredSprintPlan(
        goal="g",
        features=[PlanItem(title="fix rework", kpi="rework_rate")],
        tech_debt=[
            PlanItem(
                title="parent",
                kpi="ci_duration",
                subtasks=[PlanItem(title="sub")],
            )
        ],
    )
    with tempfile.TemporaryDirectory() as td:
        store = TaskStore(Path(td) / "tasks.json")
        tasks = refine_decision(d, task_store=store)
    by_title = {t.title: t for t in tasks}
    assert by_title["fix rework"].payload["kpi"] == "rework_rate"
    assert by_title["[parent] sub"].payload["kpi"] == "ci_duration"
