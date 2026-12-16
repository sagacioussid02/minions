"""Lanes (openspec always-busy-crew, task 1): the mapping, the sweep record, the store."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from minions.initiative.collect import CollectorReport, SweepSignals
from minions.initiative.collectors import DEFAULT_COLLECTORS
from minions.initiative.run import _record_lane_sweeps
from minions.lanes.model import (
    COLLECTOR_LANE,
    LANES,
    LaneSweep,
    lane_of_item,
    lane_of_task,
    sweeps_from_reports,
)
from minions.lanes.store import LaneSweepStore

T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
TENANT = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


def test_there_are_nine_lanes() -> None:
    assert len(LANES) == 9 and len(set(LANES)) == 9


def test_every_default_collector_sweeps_a_lane() -> None:
    assert {c.name for c in DEFAULT_COLLECTORS} <= set(COLLECTOR_LANE)


def test_task_lanes_come_from_category_and_role() -> None:
    assert lane_of_task("feature") == "feature"
    assert lane_of_task("tech_debt") == "maintainability"
    assert lane_of_task("ops") == "devops"
    assert lane_of_task("docs") == "enhancement"
    # The security champion's work is security whatever its category.
    assert lane_of_task("bug", "security_champion") == "security"


def test_nothing_is_unlabelled() -> None:
    assert lane_of_task("something-new") in LANES
    assert lane_of_item("something-new") in LANES


def test_an_item_follows_the_collector_that_found_it() -> None:
    assert lane_of_item("chore", "dependabot") == "infrastructure"
    assert lane_of_item("ops", "health") == "incident"
    assert lane_of_item("bug") == "bug"


def test_a_lane_with_findings_is_found() -> None:
    sweeps = sweeps_from_reports(
        TENANT, "demo", [("ci", 2, None, None), ("workflows", 0, None, None)], T0
    )
    (devops,) = sweeps
    assert devops.lane == "devops" and devops.outcome == "found" and devops.signals_found == 2


def test_a_swept_lane_with_no_signals_is_nothing_found() -> None:
    (s,) = sweeps_from_reports(TENANT, "demo", [("health", 0, None, None)], T0)
    assert s.lane == "incident" and s.outcome == "nothing_found" and s.detail is None


def test_a_lane_whose_collectors_were_all_skipped_is_skipped_not_empty() -> None:
    (s,) = sweeps_from_reports(TENANT, "demo", [("ci", 0, "no github", None)], T0)
    assert s.outcome == "skipped" and "no github" in (s.detail or "")


def test_a_failing_collector_is_an_error_not_nothing_found() -> None:
    (s,) = sweeps_from_reports(TENANT, "demo", [("ci", 0, None, "timed out after 60s")], T0)
    assert s.outcome == "error" and "timed out" in (s.detail or "")


def test_a_finding_wins_over_a_failed_sibling() -> None:
    (s,) = sweeps_from_reports(
        TENANT, "demo", [("ci", 0, None, "boom"), ("workflows", 1, None, None)], T0
    )
    assert s.outcome == "found"


def test_only_lanes_that_have_a_collector_are_recorded() -> None:
    sweeps = sweeps_from_reports(TENANT, "demo", [("not-a-collector", 3, None, None)], T0)
    assert sweeps == []


def _sweep(lane: str, at: datetime, tenant: str = TENANT, project: str = "demo") -> LaneSweep:
    return LaneSweep(
        tenant_id=tenant, project=project, lane=lane, swept_at=at,  # type: ignore[arg-type]
        outcome="nothing_found",
    )  # fmt: skip


def test_the_store_returns_the_newest_sweep_per_lane(tmp_path: Path) -> None:
    store = LaneSweepStore(tmp_path / "s.json")
    now = datetime.now(UTC)
    store.record([_sweep("bug", now - timedelta(hours=2)), _sweep("devops", now)])
    store.record([_sweep("bug", now - timedelta(minutes=5))])
    latest = {s.lane: s for s in store.latest(TENANT, "demo")}
    assert set(latest) == {"bug", "devops"}
    assert latest["bug"].swept_at == now - timedelta(minutes=5)


def test_two_tenants_with_the_same_project_name_stay_apart(tmp_path: Path) -> None:
    store = LaneSweepStore(tmp_path / "s.json")
    now = datetime.now(UTC)
    store.record([_sweep("bug", now), _sweep("devops", now, tenant=OTHER)])
    assert [s.lane for s in store.latest(TENANT, "demo")] == ["bug"]
    assert [s.lane for s in store.latest(OTHER, "demo")] == ["devops"]


def test_old_sweeps_are_dropped_on_write(tmp_path: Path) -> None:
    store = LaneSweepStore(tmp_path / "s.json")
    now = datetime.now(UTC)
    store.record([_sweep("bug", now - timedelta(days=30))])
    store.record([_sweep("devops", now)])
    assert [s.lane for s in store.latest(TENANT, "demo")] == ["devops"]


def test_the_run_records_what_each_lane_found(tmp_path: Path) -> None:
    store = LaneSweepStore(tmp_path / "s.json")
    ctx = SimpleNamespace(tenant_id=TENANT, project="demo", now=datetime.now(UTC))
    sweep = SweepSignals(
        project="demo",
        reports=[CollectorReport("ci", signals=1), CollectorReport("health", signals=0)],
    )
    _record_lane_sweeps(store, ctx, sweep)  # type: ignore[arg-type]
    got = {s.lane: s.outcome for s in store.latest(TENANT, "demo")}
    assert got == {"devops": "found", "incident": "nothing_found"}


def test_a_store_that_cannot_write_never_fails_the_sweep() -> None:
    class Broken:
        def record(self, sweeps: list[LaneSweep]) -> None:
            raise RuntimeError("db down")

        def latest(self, tenant_id: str, project: str) -> list[LaneSweep]:
            return []

    ctx = SimpleNamespace(tenant_id=TENANT, project="demo", now=datetime.now(UTC))
    sweep = SweepSignals(project="demo", reports=[CollectorReport("ci", signals=1)])
    _record_lane_sweeps(Broken(), ctx, sweep)  # type: ignore[arg-type]


def test_no_store_means_no_recording() -> None:
    ctx = SimpleNamespace(tenant_id=TENANT, project="demo", now=datetime.now(UTC))
    _record_lane_sweeps(None, ctx, SweepSignals(project="demo"))  # type: ignore[arg-type]
