"""The launch budget, its holds and warnings (launch mode, task 7a)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from minions import activity
from minions.activity import ActivityEntry
from minions.budget import BudgetBreachError, assert_can_run_engineer, evaluate
from minions.cost import CostEntry, append_entry
from minions.launch import budget as lb
from minions.launch.budget_watch import HOLD, WARNING, watch
from minions.models.manifest import load_active_manifests

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_LAUNCH", "on")
    # Launch work now fails closed when no operator daily cap is set
    # (audit Finding 4a), so give these launch-budget tests a configured,
    # unreached operator cap with zero cohort spend.
    from minions.launch import operator_cap as oc

    monkeypatch.setenv(oc.USD_ENV, "1000")
    monkeypatch.setattr(oc, "read_day_totals", lambda _since: oc.DayTotals(0.0, 0))
    oc._cache.update(at=0.0, key=None, status=None)


def _manifest(**over: Any) -> Any:
    base = next(iter(load_active_manifests(REPO_ROOT / "projects").values()))
    fields = {
        "tenant_id": "t1",
        "launch_eligible": True,
        "monthly_budget_usd": 1000.0,
        **over,
    }
    return base.model_copy(update=fields)


def _decisions(m: Any, n: int) -> list[Any]:
    return [
        SimpleNamespace(
            project=m.name,
            tenant_id=m.tenant_id,
            sprint_number=i + 1,
            status="approved",
            summary="Sprint",
        )
        for i in range(n)
    ]


def _spend(path: Path, m: Any, usd: float, *, project: str | None = None) -> None:
    append_entry(
        CostEntry(
            timestamp=NOW - timedelta(hours=1),
            project=m.name if project is None else project,
            decision_id="",
            role="engineer",
            model="m",
            input_tokens=1,
            output_tokens=1,
            cost_usd=usd,
            tenant_id=m.tenant_id,
        ),
        path=path,
    )


def test_shares_and_limits() -> None:
    assert lb.cumulative_share(1) == 0.4
    assert lb.cumulative_share(2) == 0.7
    assert lb.cumulative_share(3) == 1.0
    assert lb.cumulative_share(4) == 1.0  # an extension sprint has the whole of it
    s1 = lb.compute(15.0, 5.99, 1)
    assert s1.share_limit_usd == 6.0 and s1.held is False
    assert lb.compute(15.0, 6.0, 1).held is True
    assert lb.compute(15.0, 6.0, 2).held is False  # sprint 2 has 70%
    assert lb.compute(15.0, 10.5, 1).warn is True  # 70% of the whole budget
    assert lb.compute(15.0, 10.49, 3).warn is False


def test_default_and_owner_budget() -> None:
    assert lb.budget_for(_manifest()) == 15.0
    assert lb.budget_for(_manifest(launch_budget_usd=20.0)) == 20.0


def test_only_launch_projects_have_a_launch_budget(tmp_path: Path) -> None:
    log = tmp_path / "cost.jsonl"
    m = _manifest()
    assert lb.launch_budget_for(m, cost_log_path=log, decisions=_decisions(m, 1)) is not None
    assert lb.launch_budget_for(m, cost_log_path=log, decisions=_decisions(m, 3)) is None  # over
    assert lb.launch_budget_for(_manifest(launch_eligible=False), decisions=[]) is None
    assert lb.launch_budget_for(_manifest(launch_mode="off"), decisions=[]) is None
    assert lb.launch_budget_for(_manifest(tenant_id=None), decisions=[]) is None


def test_flag_off_means_no_launch_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIONS_LAUNCH")
    m = _manifest()
    assert lb.launch_budget_for(m, decisions=_decisions(m, 1)) is None


def test_spend_counts_the_project_and_unattributed_tenant_spend(tmp_path: Path) -> None:
    log = tmp_path / "cost.jsonl"
    m = _manifest()
    _spend(log, m, 2.0)
    _spend(log, m, 1.0, project="")  # logged with no project
    got = lb.launch_budget_for(m, cost_log_path=log, decisions=_decisions(m, 0))
    assert got is not None and got.spend_usd == pytest.approx(3.0) and got.sprint == 1


def test_stricter_of_launch_and_monthly_wins(tmp_path: Path) -> None:
    log = tmp_path / "cost.jsonl"
    m = _manifest(monthly_budget_usd=1000.0)  # monthly is only ~1% used
    _spend(log, m, 12.5)  # 83% of the $15 launch budget, in sprint 3
    st = evaluate(m, cost_log_path=log, now=NOW, decisions=_decisions(m, 2))
    assert st.state == "warn" and st.fraction == pytest.approx(12.5 / 15.0)
    assert st.launch is not None and not st.launch.held
    # Outside launch the same spend is far below the monthly cap.
    plain = evaluate(_manifest(launch_eligible=False), cost_log_path=log, now=NOW, decisions=[])
    assert plain.state == "ok" and plain.launch is None


def test_a_sprint_at_its_share_is_a_breach_that_stops_engineer_runs(tmp_path: Path) -> None:
    log = tmp_path / "cost.jsonl"
    m = _manifest()
    _spend(log, m, 6.0)  # sprint 1's $6.00
    st = evaluate(m, cost_log_path=log, now=NOW, decisions=_decisions(m, 0))
    assert st.state == "breach"
    with pytest.raises(BudgetBreachError) as e:
        assert_can_run_engineer(st)
    assert "launch" in str(e.value) and "raises the launch budget" in str(e.value)
    assert "sprint 1" in st.describe()
    # Sprint 2's share opens when sprint 1 is approved.
    again = evaluate(m, cost_log_path=log, now=NOW, decisions=_decisions(m, 1))
    assert again.state == "ok"


def test_raising_the_budget_lifts_the_hold(tmp_path: Path) -> None:
    log = tmp_path / "cost.jsonl"
    m = _manifest()
    _spend(log, m, 6.0)
    raised = m.model_copy(update={"launch_budget_usd": 20.0})  # 40% = $8.00
    assert evaluate(raised, cost_log_path=log, now=NOW, decisions=[]).state == "ok"


def _collector() -> tuple[list[ActivityEntry], Any, Any]:
    log: list[ActivityEntry] = []
    return log, log.append, lambda: list(log)


def test_the_70_percent_warning_is_written_once(tmp_path: Path) -> None:
    cost = tmp_path / "cost.jsonl"
    m = _manifest()
    _spend(cost, m, 11.0)  # 73%
    log, write, read = _collector()
    first = watch(
        m, decisions=_decisions(m, 2), cost_log_path=cost, now=NOW, read=read, write=write
    )
    second = watch(
        m, decisions=_decisions(m, 2), cost_log_path=cost, now=NOW, read=read, write=write
    )
    assert [e.event for e in first] == [WARNING] and second == []
    # Raising the budget re-arms it at 70% of the new value.
    big = m.model_copy(update={"launch_budget_usd": 30.0})
    assert (
        watch(big, decisions=_decisions(m, 2), cost_log_path=cost, now=NOW, read=read, write=write)
        == []
    )
    _spend(cost, m, 11.0)  # 22 of 30 = 73%
    again = watch(
        big, decisions=_decisions(m, 2), cost_log_path=cost, now=NOW, read=read, write=write
    )
    assert [e.event for e in again] == [WARNING]


def test_a_hold_is_written_on_change_only_and_asks_the_owner(tmp_path: Path) -> None:
    cost = tmp_path / "cost.jsonl"
    m = _manifest()
    _spend(cost, m, 6.0)
    log, write, read = _collector()
    kw: dict[str, Any] = {"cost_log_path": cost, "now": NOW, "read": read, "write": write}
    first = watch(m, decisions=_decisions(m, 0), **kw)
    assert [e.event for e in first] == [HOLD]
    assert first[0].extra["held"] is True
    assert (
        first[0].extra["question"]
        == "Sprint 1 has used its $6.00. Raise the launch budget, or let it wait?"
    )
    assert watch(m, decisions=_decisions(m, 0), **kw) == []  # unchanged, nothing new
    later = watch(
        m.model_copy(update={"launch_budget_usd": 20.0}), decisions=_decisions(m, 0), **kw
    )
    assert [e.event for e in later] == [HOLD] and later[0].extra["held"] is False
    assert (
        watch(m.model_copy(update={"launch_budget_usd": 20.0}), decisions=_decisions(m, 0), **kw)
        == []
    )


def test_not_in_launch_writes_nothing(tmp_path: Path) -> None:
    log, write, read = _collector()
    assert watch(_manifest(launch_eligible=False), decisions=[], read=read, write=write) == []
    assert log == []


def test_activity_extra_survives_a_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    activity.append(
        ActivityEntry(
            timestamp=NOW,
            event="autonomous_action",
            run_id="r1",
            crew="autonomy",
            project="p",
            decision_id="d1",
            agents=(),
            tenant_id="t1",
            extra={"outcome": "merge", "shadow": False},
        ),
        path=path,
    )
    (got,) = activity.read_events(["autonomous_action"], project="p", tenant_id="t1", path=path)
    assert got.extra == {"outcome": "merge", "shadow": False}
    assert activity.read_events(["autonomous_action"], project="other", path=path) == []
    assert activity.read_events(["launch_sprint_closed"], path=path) == []
