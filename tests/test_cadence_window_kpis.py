"""Sprint-window KPI readings: bounded inputs, not the 14-day rolling value."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from minions.cadence import FloorResult, KpiDefinition, KpiState, build_snapshot
from minions.cadence.window_kpis import WindowSource, change_readings, ci_readings
from minions.kpis import rules

END = datetime(2027, 1, 2, 8, 0, tzinfo=UTC)
START = END - timedelta(hours=1)
SRC = WindowSource(
    "t", "p", 1, "org/repo", START, END, read_at=END + timedelta(minutes=5), complete=True
)
V = {"ci_pass_rate": "v1", "ci_duration": "v1", "changes_with_tests": "v1", "rework_rate": "v1"}


def _run(i: int, at: datetime, conclusion: str = "success", **kw: Any) -> dict[str, Any]:
    return {
        "id": i,
        "status": "completed",
        "conclusion": conclusion,
        "html_url": f"https://x/runs/{i}",
        "created_at": (at - timedelta(minutes=5)).isoformat(),
        "run_started_at": (at - timedelta(minutes=4)).isoformat(),
        "updated_at": at.isoformat(),
        **kw,
    }


def _state(readings: dict[str, Any], key: str = "ci_pass_rate") -> KpiState:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=1,
        cutoff_evidence="ev",
        floor=FloorResult("crew_ready", 0, 0, 0, 0, "met"),
        definitions=[KpiDefinition(key, "v1", 90.0, "up", "%", 3)],
        readings=readings,
        items=[],
    )
    return s.kpis[0].state


def test_probe_successes_before_the_window_do_not_count() -> None:
    runs = [_run(i, END - timedelta(days=3)) for i in range(3)]
    assert rules.ci_pass_rate(runs, END).value == 100.0  # the rolling value
    r = ci_readings(runs, SRC, 3, V)
    assert r["ci_pass_rate"].samples == 0
    assert _state(r) is KpiState.INSUFFICIENT_SAMPLES


def test_probe_successes_after_the_cutoff_do_not_count() -> None:
    runs = [_run(i, END + timedelta(minutes=10 + i)) for i in range(3)]
    assert ci_readings(runs, SRC, 3, V)["ci_pass_rate"].samples == 0


def test_probe_two_in_window_is_insufficient_with_its_count() -> None:
    runs = [_run(i, START + timedelta(minutes=10 * (i + 1))) for i in range(2)]
    r = ci_readings(runs, SRC, 3, V)
    assert r["ci_pass_rate"].samples == 2 and r["ci_pass_rate"].value is None


def test_in_window_runs_measured_once_each() -> None:
    runs = [_run(i, START + timedelta(minutes=10 * (i + 1))) for i in range(3)]
    runs.append(_run(9, START + timedelta(minutes=45), "failure"))
    runs.append(dict(runs[0]))  # a duplicate read of run 0
    r = ci_readings(runs, SRC, 3, V)
    assert r["ci_pass_rate"].samples == 4 and r["ci_pass_rate"].value == 75.0
    assert _state(r) is KpiState.MISSED
    assert r["ci_duration"].value == 4.0


def test_other_repository_runs_are_excluded() -> None:
    runs = [_run(i, START + timedelta(minutes=10), repository="org/other") for i in range(3)]
    assert ci_readings(runs, SRC, 3, V)["ci_pass_rate"].samples == 0


def test_source_read_before_end_or_incomplete_gives_no_reading() -> None:
    runs = [_run(i, START + timedelta(minutes=10)) for i in range(3)]
    early = WindowSource(
        "t", "p", 1, "org/repo", START, END, read_at=END - timedelta(minutes=1), complete=True
    )
    capped = WindowSource("t", "p", 1, "org/repo", START, END, read_at=END, complete=False)
    assert ci_readings(runs, early, 3, V) == {} and ci_readings(runs, capped, 3, V) == {}
    assert _state({}) is KpiState.UNKNOWN


def test_long_window_counts_its_whole_interval() -> None:
    src = WindowSource(
        "t", "p", 1, "org/repo", END - timedelta(days=30), END, read_at=END, complete=True
    )
    runs = [_run(i, END - timedelta(days=20, minutes=i)) for i in range(3)]
    assert rules.ci_pass_rate(runs, END).value is None  # outside the rolling 14 days
    assert ci_readings(runs, src, 3, V)["ci_pass_rate"].value == 100.0


@dataclass
class _Eng:
    pr_url: str | None
    pr_state: str | None
    merged_at: datetime | None
    completed_at: datetime
    files_changed: list[str] = field(default_factory=lambda: ["src/a.py", "tests/test_a.py"])
    review_round: int = 0
    dry_run: bool = False
    skipped: bool = False
    repo: str | None = "org/repo"


def test_change_readings_bounded_by_merge_and_completion_time() -> None:
    inside = START + timedelta(minutes=20)
    runs = [
        _Eng(f"https://x/pull/{i}", "merged", inside, inside, review_round=i % 2) for i in range(3)
    ]
    runs.append(
        _Eng("https://x/pull/9", "merged", END + timedelta(minutes=1), END + timedelta(minutes=1))
    )
    runs.append(_Eng("https://x/pull/8", "merged", inside, inside, repo="org/other"))
    runs.append(runs[0])
    r = change_readings(runs, SRC, 3, V)
    assert r["changes_with_tests"].samples == 3 and r["changes_with_tests"].value == 100.0
    assert r["rework_rate"].samples == 3 and r["rework_rate"].value == 33.3


def test_readings_are_bound_and_carry_one_id_per_sample() -> None:
    runs = [_run(i, START + timedelta(minutes=10 * (i + 1))) for i in range(3)]
    r = ci_readings(runs, SRC, 3, V)["ci_pass_rate"]
    assert (r.tenant_id, r.project_id, r.window_index, r.definition_version) == ("t", "p", 1, "v1")
    assert len(r.evidence) == r.samples == 3 and len(set(r.evidence)) == 3
    assert "ci_duration" not in ci_readings(runs, SRC, 3, {"ci_pass_rate": "v1"})
