"""Sprint-window KPI readings: bounded, proven, fail-closed inputs."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from minions.cadence import CutoffReceipt, FloorResult, KpiDefinition, KpiState, build_snapshot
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
KEYS = ("ci_pass_rate", "ci_duration", "changes_with_tests", "rework_rate")
UNIT = {"ci_pass_rate": "%", "ci_duration": "min", "changes_with_tests": "%", "rework_rate": "%"}


def _src(start: datetime = START, **kw: Any) -> WindowSource:
    cut = CutoffReceipt("t", "p", 1, start, END, CUT, "wm-1", ("ev-1",))
    return WindowSource(cut, kw.get("repo", "org/repo"), kw.get("complete", True))


def _defs(min_samples: int) -> list[KpiDefinition]:
    return [
        KpiDefinition(k, "v1", 90.0, "up", UNIT[k], min_samples, scope="repo:org/repo")
        for k in KEYS
    ]


SRC = _src()
D3, D1 = _defs(3), _defs(1)


def _ci(i: int, at: datetime, conclusion: str = "success", **kw: Any) -> CiRunReceipt:
    base: dict[str, Any] = {
        "tenant_id": "t",
        "project_id": "p",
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
        cutoff=SRC.cutoff,
        floor=FloorResult("crew_ready", 0, 0, 0, 0, "met"),
        definitions=[d for d in D3 if d.key == key],
        readings=readings,
        items=[],
    )
    return s.kpis[0].state


# ---- the original probes ------------------------------------------------------------


def test_probe_successes_before_the_window_do_not_count() -> None:
    runs = [_ci(i, END - timedelta(days=3)) for i in range(3)]
    r = ci_readings(runs, SRC, D3)
    assert r["ci_pass_rate"].samples == 0 and _state(r) is KpiState.INSUFFICIENT_SAMPLES


def test_probe_completed_after_the_window_do_not_count() -> None:
    runs = [_ci(i, END + timedelta(minutes=1 + i)) for i in range(3)]
    assert ci_readings(runs, SRC, D3)["ci_pass_rate"].samples == 0


def test_probe_two_in_window_is_insufficient_with_its_count() -> None:
    r = ci_readings([_ci(i, _in(i)) for i in range(2)], SRC, D3)
    assert r["ci_pass_rate"].samples == 2 and r["ci_pass_rate"].value is None


def test_long_window_counts_its_whole_interval() -> None:
    src = _src(start=END - timedelta(days=30))
    runs = [_ci(i, END - timedelta(days=20, minutes=i)) for i in range(3)]
    assert ci_readings(runs, src, D3)["ci_pass_rate"].value == 100.0


# ---- cutoff, scope, dedup, malformed --------------------------------------------------


def test_observed_after_the_cutoff_is_not_on_time() -> None:
    runs = [_ci(i, _in(i), observed_at=CUT + timedelta(minutes=1)) for i in range(3)]
    assert ci_readings(runs, SRC, D3)["ci_pass_rate"].samples == 0


def test_measured_once_each_with_exact_sample_ids() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)] + [_ci(9, _in(3), "failure"), _ci(0, _in(0))]
    runs.append(_ci(9, _in(3), "success", attempt=2))  # a second attempt is its own sample
    r = ci_readings(runs, SRC, D3)
    assert r["ci_pass_rate"].samples == 5 and r["ci_pass_rate"].value == 80.0
    assert len(set(r["ci_pass_rate"].evidence)) == 5 and _state(r) is KpiState.MISSED


@pytest.mark.parametrize("order", [1, -1])
def test_same_attempt_two_conclusions_is_unknown(order: int) -> None:
    runs = [_ci(i, _in(i)) for i in range(3)] + [_ci(0, _in(0), "failure")]
    assert ci_readings(runs[::order], SRC, D3) == {}


def test_other_repository_runs_are_excluded() -> None:
    runs = [_ci(i, _in(i), repo="org/other") for i in range(3)]
    assert ci_readings(runs, SRC, D3)["ci_pass_rate"].samples == 0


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
    assert ci_readings(runs, SRC, D3) == {}


def test_min_samples_zero_or_unusable_source_gives_no_reading() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)]
    assert ci_readings(runs, SRC, _defs(0)) == {}
    assert ci_readings(runs, _src(complete=False), D3) == {}
    assert ci_readings(runs, _src(repo=" "), D3) == {}
    with pytest.raises(ValueError):  # a cutoff before the window's end is no receipt
        CutoffReceipt("t", "p", 1, START, END, END - timedelta(minutes=1), "wm", ("ev",))
    assert ci_readings([], SRC, D3)["ci_pass_rate"].samples == 0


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
    r = change_readings(rows, SRC, D3)
    assert r["changes_with_tests"].samples == 3 and r["changes_with_tests"].value == 100.0
    assert "https://github.com/org/repo/pull/6" not in r["changes_with_tests"].evidence
    assert r["rework_rate"].samples == 5  # 0,1,2,6 and the unverified 8 completed in the window


@pytest.mark.parametrize("order", [1, -1])
def test_conflicting_change_is_unknown(order: int) -> None:
    rows = [_chg(i) for i in range(3)] + [_chg(1, review_round=3)]
    assert change_readings(rows[::order], SRC, D3) == {}


def test_foreign_scope_receipt_makes_the_source_mixed() -> None:
    rows = [_chg(i) for i in range(3)] + [_chg(5, tenant_id="other")]
    assert change_readings(rows, SRC, D3) == {}


def test_change_receipt_from_a_run_record_needs_its_scope() -> None:
    run = SimpleNamespace(
        tenant_id="t", project="p", pr_url="https://github.com/Org/Repo/pull/12/",
        pr_state="merged", merged_at=_in(0), completed_at=_in(0), files_changed=["a.py"],
        review_round=0, dry_run=False, skipped=False,
    )  # fmt: skip
    ok = change_receipt(run, tenant_id="t", project_id="p", observed_at=CUT, merge_verified=True)
    assert (
        ok is not None and ok.repo == "org/repo" and (ok.pr_url or "").endswith("/org/repo/pull/12")
    )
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
    assert foreign is not None and change_readings([foreign], SRC, D1)["rework_rate"].samples == 0


def test_rolling_formulas_unchanged() -> None:
    runs = [{"status": "completed", "conclusion": "success", "created_at": END.isoformat()}] * 3
    assert rules.ci_pass_rate(runs, END).value == 100.0


# ---- r3 probes: one shared contract, observation order, identity ----------------------


def test_readings_bind_the_shared_cutoff_and_definition_digest() -> None:
    r = ci_readings([_ci(i, _in(i)) for i in range(3)], SRC, D3)["ci_pass_rate"]
    d = next(d for d in D3 if d.key == "ci_pass_rate")
    assert r.cutoff_receipt == SRC.cutoff.receipt_id and r.definition_digest == d.digest
    assert (r.source, r.scope) == ("computed", "repo:org/repo")
    assert _state({"ci_pass_rate": r}) is KpiState.MET


def test_only_computed_definitions_for_this_repo_are_produced() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)]
    other = [replace(d, scope="repo:org/other") for d in D3]
    owner = [replace(d, source="owner_reported") for d in D3]
    assert ci_readings(runs, SRC, other) == {} and ci_readings(runs, SRC, owner) == {}


def test_ci_observed_before_completion_is_unknown() -> None:
    runs = [_ci(i, _in(i), observed_at=_in(i) - timedelta(minutes=1)) for i in range(3)]
    assert ci_readings(runs, SRC, D3) == {}


def test_one_attempt_with_two_heads_is_unknown_not_two_samples() -> None:
    runs = [_ci(0, _in(0)), _ci(0, _in(0), head_sha="g" * 40), _ci(1, _in(1))]
    assert ci_readings(runs, SRC, D3) == {}


def test_ci_receipt_from_another_scope_is_unknown() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)] + [_ci(5, _in(0), tenant_id="other")]
    assert ci_readings(runs, SRC, D3) == {}


def test_foreign_pr_under_a_local_repo_claim_is_unknown() -> None:
    rows = [
        _chg(i, pr_url=f"https://github.com/foreign/repo/pull/{i}") for i in range(3)
    ]  # repo field still says org/repo
    assert change_readings(rows, SRC, D3) == {}


def test_one_pr_however_spelled_is_one_sample() -> None:
    rows = [
        _chg(1),
        _chg(1, pr_url="https://github.com/ORG/Repo/pull/1/"),
        _chg(1, pr_url="https://github.com/org/repo/pull/01"),
    ]
    r = change_readings(rows, SRC, D1)
    assert r["rework_rate"].samples == 1
    assert r["rework_rate"].evidence == ("https://github.com/org/repo/pull/1",)


@pytest.mark.parametrize("field", ["merged_at", "completed_at"])
def test_change_observed_before_merge_or_completion_is_unknown(field: str) -> None:
    rows = [_chg(i, observed_at=_in(0) - timedelta(minutes=1)) for i in range(3)]
    assert getattr(rows[0], field) > rows[0].observed_at
    assert change_readings(rows, SRC, D3) == {}


@pytest.mark.parametrize(
    "args",
    [("", "p", 1), ("t", " ", 1), ("t", "p", -1)],
)
def test_blank_scope_or_negative_window_is_no_receipt(args: tuple[str, str, int]) -> None:
    with pytest.raises(ValueError):
        CutoffReceipt(*args, START, END, CUT, "wm", ("ev",))


# ---- r4 probes: semantic units, conflicts grouped before selection --------------------


def _dur(unit: str, target: float) -> KpiDefinition:
    return KpiDefinition("ci_duration", "v1", target, "down", unit, 3, scope="repo:org/repo")


def test_duration_is_reported_in_the_frozen_unit() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)]  # 4-minute runs
    sec = _dur("seconds", 120.0)
    r = ci_readings(runs, SRC, [sec])["ci_duration"]
    assert r.value == 240.0
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=1,
        cutoff=SRC.cutoff,
        floor=FloorResult("crew_ready", 0, 0, 0, 0, "met"),
        definitions=[sec],
        readings={"ci_duration": r},
        items=[],
    )
    assert s.kpis[0].state is KpiState.MISSED
    assert ci_readings(runs, SRC, [_dur("min", 5.0)])["ci_duration"].value == 4.0


@pytest.mark.parametrize("unit", ["%", "hours", "", "ms"])
def test_unsupported_unit_gets_no_reading(unit: str) -> None:
    runs = [_ci(i, _in(i)) for i in range(3)]
    assert ci_readings(runs, SRC, [_dur(unit, 1.0)]) == {}
    rate = KpiDefinition("ci_pass_rate", "v1", 90.0, "up", "ratio", 3, scope="repo:org/repo")
    assert ci_readings(runs, SRC, [rate]) == {}


def test_conflict_outside_the_window_still_makes_the_attempt_unknown() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)]
    late_end = END + timedelta(minutes=1)
    runs.append(_ci(0, late_end, "failure", observed_at=late_end))  # same run+attempt as #0
    assert ci_readings(runs, SRC, D3) == {}


@pytest.mark.parametrize("conclusion", ["cancelled", "skipped", "neutral"])
def test_conflict_with_an_uncounted_conclusion_is_unknown(conclusion: str) -> None:
    runs = [_ci(i, _in(i)) for i in range(3)] + [_ci(0, _in(0), conclusion)]
    assert ci_readings(runs, SRC, D3) == {}


def test_late_receipt_after_cutoff_is_excluded_not_a_conflict() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)]
    runs.append(_ci(0, _in(0), "failure", observed_at=CUT + timedelta(minutes=1)))
    r = ci_readings(runs, SRC, D3)["ci_pass_rate"]
    assert r.samples == 3 and r.value == 100.0


def test_different_attempts_are_not_a_conflict() -> None:
    runs = [_ci(i, _in(i)) for i in range(3)] + [_ci(0, _in(0), "failure", attempt=2)]
    assert ci_readings(runs, SRC, D3)["ci_pass_rate"].samples == 4
