"""Sprint-window KPI readings: bounded, proven, fail-closed inputs."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from minions.cadence import FloorResult, KpiDefinition, KpiState, build_snapshot
from minions.cadence.window_kpis import (
    ChangeReceipt,
    CiRunReceipt,
    WindowSource,
    change_readings,
    change_receipt,
    ci_readings,
)
from minions.kpis import rules

END = datetime(2027, 1, 2, 8, 0, tzinfo=UTC)
START = END - timedelta(hours=1)
CUT = END + timedelta(minutes=5)
SRC = WindowSource("t", "p", 1, "org/repo", START, END, CUT, "ev-1", complete=True)
V = {"ci_pass_rate": "v1", "ci_duration": "v1", "changes_with_tests": "v1", "rework_rate": "v1"}


def _ci(i: int, at: datetime, conclusion: str = "success", **kw: Any) -> CiRunReceipt:
    base: dict[str, Any] = {
        "repo": "org/repo",
        "run_id": str(i),
        "attempt": 1,
        "head_sha": "h" * 40,
        "conclusion": conclusion,
        "started_at": at - timedelta(minutes=4),
        "completed_at": at,
        "observed_at": at + timedelta(minutes=1),
    }
    base.update(kw)
    return CiRunReceipt(**base)


def _in(i: int) -> datetime:
    return START + timedelta(minutes=10 * (i + 1))


def _state(readings: dict[str, Any], key: str = "ci_pass_rate") -> KpiState:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=1,
        cutoff_evidence="ev-1",
        floor=FloorResult("crew_ready", 0, 0, 0, 0, "met"),
        definitions=[KpiDefinition(key, "v1", 90.0, "up", "%", 3)],
        readings=readings,
        items=[],
        cutoff_at=CUT,
    )
    return s.kpis[0].state


# ---- the original probes ------------------------------------------------------------


def test_probe_successes_before_the_window_do_not_count() -> None:
    runs = [_ci(i, END - timedelta(days=3)) for i in range(3)]
    r = ci_readings(runs, SRC, 3, V)
    assert r["ci_pass_rate"].samples == 0 and _state(r) is KpiState.INSUFFICIENT_SAMPLES


def test_probe_completed_after_the_window_do_not_count() -> None:
    runs = [_ci(i, END + timedelta(minutes=1 + i)) for i in range(3)]
    assert ci_readings(runs, SRC, 3, V)["ci_pass_rate"].samples == 0


def test_probe_two_in_window_is_insufficient_with_its_count() -> None:
    r = ci_readings([_ci(i, _in(i)) for i in range(2)], SRC, 3, V)
    assert r["ci_pass_rate"].samples == 2 and r["ci_pass_rate"].value is None


def test_long_window_counts_its_whole_interval() -> None:
    src = replace(SRC, start=END - timedelta(days=30))
    runs = [_ci(i, END - timedelta(days=20, minutes=i)) for i in range(3)]
    assert ci_readings(runs, src, 3, V)["ci_pass_rate"].value == 100.0


# ---- cutoff, scope, dedup, malformed --------------------------------------------------


def test_observed_after_the_cutoff_is_not_on_time() -> None:
    runs = [_ci(i, _in(i), observed_at=CUT + timedelta(minutes=1)) for i in range(3)]
    assert ci_readings(runs, SRC, 3, V)["ci_pass_rate"].samples == 0


def test_measured_once_each_with_exact_sample_ids() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)] + [_ci(9, _in(3), "failure"), _ci(0, _in(0))]
    runs.append(_ci(9, _in(3), "success", attempt=2))  # a second attempt is its own sample
    r = ci_readings(runs, SRC, 3, V)
    assert r["ci_pass_rate"].samples == 5 and r["ci_pass_rate"].value == 80.0
    assert len(set(r["ci_pass_rate"].evidence)) == 5 and _state(r) is KpiState.MISSED


@pytest.mark.parametrize("order", [1, -1])
def test_same_attempt_two_conclusions_is_unknown(order: int) -> None:
    runs = [_ci(i, _in(i)) for i in range(3)] + [_ci(0, _in(0), "failure")]
    assert ci_readings(runs[::order], SRC, 3, V) == {}


def test_other_repository_runs_are_excluded() -> None:
    runs = [_ci(i, _in(i), repo="org/other") for i in range(3)]
    assert ci_readings(runs, SRC, 3, V)["ci_pass_rate"].samples == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"completed_at": datetime(2027, 1, 2, 7, 30)},  # naive
        {"started_at": END},  # starts after it completes
        {"attempt": 0},
        {"head_sha": ""},
        {"repo": ""},
    ],
)
def test_malformed_receipt_makes_the_metric_unknown(bad: dict[str, Any]) -> None:
    runs = [_ci(0, _in(0), **bad), _ci(1, _in(1)), _ci(2, _in(2))]
    assert ci_readings(runs, SRC, 3, V) == {}


def test_min_samples_zero_or_unusable_source_gives_no_reading() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)]
    assert ci_readings(runs, SRC, 0, V) == {}
    assert ci_readings(runs, replace(SRC, complete=False), 3, V) == {}
    assert ci_readings(runs, replace(SRC, cutoff_at=END - timedelta(minutes=1)), 3, V) == {}
    assert ci_readings([], SRC, 3, V)["ci_pass_rate"].samples == 0


# ---- changes --------------------------------------------------------------------------


def _chg(n: int, **kw: Any) -> ChangeReceipt:
    at = _in(0)
    base: dict[str, Any] = {
        "tenant_id": "t",
        "project_id": "p",
        "repo": "org/repo",
        "pr_url": f"https://github.com/org/repo/pull/{n}",
        "pr_state": "merged",
        "merged_at": at,
        "merge_verified": True,
        "completed_at": at,
        "observed_at": at + timedelta(minutes=1),
        "files_changed": ["src/a.py", "tests/test_a.py"],
        "review_round": n % 2,
    }
    base.update(kw)
    return ChangeReceipt(**base)


def test_change_readings_count_verified_in_scope_merges_once() -> None:
    rows = [_chg(i) for i in range(3)] + [_chg(0)]
    rows.append(_chg(8, merge_verified=False))
    rows.append(_chg(9, dry_run=True))
    rows.append(_chg(7, repo="org/other", pr_url="https://github.com/org/other/pull/7"))
    rows.append(_chg(6, files_changed=["docs/readme.md"]))
    r = change_readings(rows, SRC, 3, V)
    assert r["changes_with_tests"].samples == 3 and r["changes_with_tests"].value == 100.0
    assert "https://github.com/org/repo/pull/6" not in r["changes_with_tests"].evidence
    assert r["rework_rate"].samples == 5  # 0,1,2,6 and the unverified 8 completed in the window


@pytest.mark.parametrize("order", [1, -1])
def test_conflicting_change_is_unknown(order: int) -> None:
    rows = [_chg(i) for i in range(3)] + [_chg(1, review_round=3)]
    assert change_readings(rows[::order], SRC, 3, V) == {}


def test_foreign_scope_receipt_makes_the_source_mixed() -> None:
    rows = [_chg(i) for i in range(3)] + [_chg(5, tenant_id="other")]
    assert change_readings(rows, SRC, 3, V) == {}


def test_change_receipt_from_a_run_record_needs_its_scope() -> None:
    run = SimpleNamespace(
        tenant_id="t", project="p", pr_url="https://github.com/Org/Repo/pull/12/",
        pr_state="merged", merged_at=_in(0), completed_at=_in(0), files_changed=["a.py"],
        review_round=0, dry_run=False, skipped=False,
    )  # fmt: skip
    ok = change_receipt(run, tenant_id="t", project_id="p", observed_at=CUT, merge_verified=True)
    assert ok is not None and ok.repo == "org/repo" and ok.pr_url.endswith("/org/repo/pull/12")
    assert (
        change_receipt(run, tenant_id="u", project_id="p", observed_at=CUT, merge_verified=True)
        is None
    )
    bad = replace(ok, pr_url=None) if ok else None
    assert bad is not None
    run.pr_url = "https://github.com/foreign/repo/pull/3"
    foreign = change_receipt(
        run, tenant_id="t", project_id="p", observed_at=CUT, merge_verified=True
    )
    assert foreign is not None and change_readings([foreign], SRC, 1, V)["rework_rate"].samples == 0


def test_rolling_formulas_unchanged() -> None:
    runs = [{"status": "completed", "conclusion": "success", "created_at": END.isoformat()}] * 3
    assert rules.ci_pass_rate(runs, END).value == 100.0
