"""Launch mode: derived sprint, computed cadence, raised caps (task 6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from minions.jobs import JobKind
from minions.jobs.fake import FakeJobStore
from minions.launch.mode import (
    apply_launch_caps,
    effective_manifest,
    planning_directive,
    settings_for,
    settings_for_manifest,
    sprints_counted,
)
from minions.models.manifest import Manifest
from minions.scheduled.scheduler import (
    ProjectInput,
    SchedulerInputs,
    effective_cadence,
    launch_counted,
    materialize_jobs,
    planning_blocker,
)

TID = "11111111-1111-1111-1111-111111111111"
A = UUID(TID)
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _flag_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_LAUNCH", "on")


def _m(**kw: Any) -> Manifest:
    raw: dict[str, Any] = {
        "name": "demo", "description": "d", "owner": "o@example.com",
        "source": {"kind": "github", "repo": "acme-labs/demo-site"},
        "weekly_budget_usd": 10, "monthly_budget_usd": 40, "tenant_id": TID, "launch_eligible": True,
    }  # fmt: skip
    raw.update(kw)
    return Manifest.model_validate(raw)


def _d(sprint: int | None, status: str = "approved", **kw: Any) -> SimpleNamespace:
    base: dict[str, Any] = {"project": "demo", "tenant_id": TID, "sprint_number": sprint,
                            "status": status, "summary": "Sprint"}  # fmt: skip
    base.update(kw)
    return SimpleNamespace(**base)


class _Store:
    def __init__(self, ds: list[SimpleNamespace]) -> None:
        self.ds = ds

    def list_all(self) -> list[SimpleNamespace]:
        return self.ds


# ---- the derived sprint -------------------------------------------------------


def test_the_sprint_is_derived_from_approved_decisions() -> None:
    assert sprints_counted([], "demo", TID) == 0
    one = [_d(1)]
    assert sprints_counted(one, "demo", TID) == 1
    s = settings_for(1)
    assert s is not None and s.sprint == 2  # "one sprint approved: launch sprint 2"


def test_rejected_pending_dry_run_and_other_projects_do_not_count() -> None:
    ds = [_d(1, "rejected"), _d(2, "pending"), _d(3, summary="[DRY RUN] x"),
          _d(4, project="other"), _d(5, tenant_id="x"), _d(None)]  # fmt: skip
    assert sprints_counted(ds, "demo", TID) == 0
    assert sprints_counted([*ds, _d(6, "executed")], "demo", TID) == 1


def test_a_sprint_split_into_decisions_counts_once_and_dossier_merges_never() -> None:
    # Review of #602: HQ counted distinct sprints while this counted rows, so
    # the launch line and the planner disagreed about which sprint was next.
    ds = [_d(1), _d(1, "executed"), _d(2), _d(3, type="dossier_merge")]
    assert sprints_counted(ds, "demo", TID) == 2


def test_the_scheduler_launch_query_uses_the_same_rule() -> None:
    import inspect

    from minions.scheduled import scheduler

    src = inspect.getsource(scheduler)
    i = src.index("COUNT(DISTINCT sprint_number) FILTER (WHERE status IN ('approved', 'executed'))")
    block = src[i : i + 400]
    assert "type <> 'dossier_merge'" in block
    assert "[DRY RUN]" in block


def test_settings_by_sprint_and_the_end_of_launch() -> None:
    s0, s1, s2 = settings_for(0), settings_for(1), settings_for(2)
    assert s0 and s1 and s2
    assert (s0.max_plan_items, s1.max_plan_items, s2.max_plan_items) == (12, 10, 10)
    assert (s0.planning_gap_hours, s1.planning_gap_hours, s2.planning_gap_hours) == (24, 24, 48)
    assert s1.scrum_hours == 24 and s1.max_open_prs == 8 and s1.initiative_hours == 6
    assert settings_for(3) is None


def test_extension_runs_one_more_sprint_on_sprint_three_settings() -> None:
    s = settings_for(3, extended=True)
    assert s is not None and s.sprint == 4 and s.max_plan_items == 10 and s.planning_gap_hours == 48
    assert settings_for(4, extended=True) is None


def test_a_project_with_twenty_two_sprints_is_never_in_launch() -> None:
    ds = [_d(i) for i in range(1, 23)]
    assert settings_for_manifest(_m(), ds) is None


def test_existing_projects_flag_off_and_owner_off_are_never_in_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert settings_for_manifest(_m(launch_eligible=False), []) is None
    assert settings_for_manifest(_m(launch_mode="off"), []) is None
    assert settings_for_manifest(_m(tenant_id=None), []) is None
    assert settings_for_manifest(_m(), []) is not None
    monkeypatch.delenv("MINIONS_LAUNCH")
    assert settings_for_manifest(_m(), []) is None


# ---- caps ---------------------------------------------------------------------


def test_launch_raises_caps_but_never_lowers_them() -> None:
    m = _m()
    raised = apply_launch_caps(m, settings_for(0))
    assert raised.flow_control.max_open_prs == 8
    assert raised.initiative.max_in_flight == 6 and raised.initiative.lane_floor == 2
    big = _m(flow_control={"max_open_prs": 12})
    assert apply_launch_caps(big, settings_for(0)).flow_control.max_open_prs == 12
    assert m.flow_control.max_open_prs == 5  # the original is untouched


def test_effective_manifest_reads_decisions_only_for_launch_projects() -> None:
    class Boom:
        def list_all(self) -> list[Any]:
            raise AssertionError("must not be read")

    plain = _m(launch_eligible=False)
    assert effective_manifest(plain, Boom()) is plain
    assert effective_manifest(_m(), _Store([_d(1), _d(2), _d(3)])).flow_control.max_open_prs == 5
    assert effective_manifest(_m(), _Store([_d(1)])).flow_control.max_open_prs == 8


# ---- the scheduler ------------------------------------------------------------


def _p(**kw: Any) -> ProjectInput:
    base: dict[str, Any] = {
        "tenant_id": A,
        "project": "demo",
        "created_at": NOW - timedelta(days=30),
    }
    base.update(kw)
    return ProjectInput(**base)


def test_launch_cadence_is_computed_and_normal_cadence_returns_by_itself() -> None:
    assert effective_cadence(_p()) == (168, 168)
    assert effective_cadence(_p(launch_counted=1)) == (24, 24)
    assert effective_cadence(_p(launch_counted=2)) == (48, 24)
    assert effective_cadence(_p(launch_counted=3)) == (168, 168)  # launch over, nothing to clean up


def test_planning_in_launch_does_not_wait_for_prs_but_waits_for_a_pending_proposal() -> None:
    inflight = _p(launch_counted=1, in_flight_sprint=1)
    assert planning_blocker(inflight) is None
    assert planning_blocker(_p(in_flight_sprint=1)) is not None  # not in launch: unchanged
    assert "not run" in (planning_blocker(_p(launch_counted=1, launch_unexecuted_sprint=1)) or "")
    assert "approval" in (planning_blocker(_p(launch_counted=1, pending_proposal_sprint=2)) or "")


def test_the_job_is_scheduled_on_the_launch_gap_and_daily_scrum() -> None:
    store = FakeJobStore()
    p = _p(launch_counted=1, last_proposal_resolved_at=NOW)
    materialize_jobs(store, SchedulerInputs(projects=[p]), NOW)
    plan = next(j for j in store.all() if j.kind == JobKind.WEEKLY_PLANNING)
    scrum = next(j for j in store.all() if j.kind == JobKind.SCRUM)
    assert plan.run_at == NOW + timedelta(hours=24)
    assert scrum.run_at <= NOW + timedelta(hours=24)


def test_launch_counted_needs_eligibility_the_owner_and_the_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert launch_counted({"launch_eligible": True}, (2, None)) == 2
    assert launch_counted({"launch_eligible": True}, None) == 0
    assert launch_counted({}, (2, None)) is None
    assert launch_counted({"launch_eligible": True, "launch_mode": "off"}, (2, None)) is None
    monkeypatch.delenv("MINIONS_LAUNCH")
    assert launch_counted({"launch_eligible": True}, (2, None)) is None


# ---- planning guidance --------------------------------------------------------


def test_planning_directive_names_the_sprint_and_cap_and_stage() -> None:
    s = settings_for(0)
    assert s is not None
    d = planning_directive(s, stage="fresh")
    assert "LAUNCH SPRINT 1 of 3" in d and "up to 12 concrete items" in d
    assert "hardening" in planning_directive(s, stage="poc_ready")
    ext = settings_for(3, extended=True)
    assert ext is not None and "LAUNCH SPRINT 3 of 3" in planning_directive(ext, stage=None)
