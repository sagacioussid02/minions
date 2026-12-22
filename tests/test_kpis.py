"""Technical KPIs (leadership-kpis task 2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.kpis import rules
from minions.kpis.model import default_defs, is_stale
from minions.kpis.run import MIN_GAP, compute_due, compute_project
from minions.kpis.store import KpiStore

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
T = "11111111-1111-1111-1111-111111111111"


def _ci(n_ok: int, n_bad: int, minutes: float = 5) -> list[dict[str, Any]]:
    out = []
    for i in range(n_ok + n_bad):
        start = NOW - timedelta(days=1, hours=i)
        out.append({
            "status": "completed", "conclusion": "success" if i < n_ok else "failure",
            "created_at": start.isoformat(), "run_started_at": start.isoformat(),
            "updated_at": (start + timedelta(minutes=minutes)).isoformat(),
            "html_url": f"https://x/run/{i}",
        })  # fmt: skip
    return out


def _run(files: list[str], *, merged: bool = True, rounds: int = 0, days: int = 2) -> Any:
    at = NOW - timedelta(days=days)
    return SimpleNamespace(
        pr_url=f"https://github.com/o/r/pull/{abs(hash(tuple(files))) % 999}",
        pr_state="merged" if merged else "open", merged_at=at if merged else None,
        completed_at=at, files_changed=files, review_round=rounds, dry_run=False, skipped=False,
    )  # fmt: skip


def test_ci_pass_rate_and_duration() -> None:
    runs = _ci(3, 1, minutes=8)
    m = rules.ci_pass_rate(runs, NOW)
    assert (m.value, m.samples) == (75.0, 4) and m.evidence == ("https://x/run/3",)
    assert rules.ci_duration(runs, NOW).value == 8.0


def test_too_few_samples_is_not_measured_never_zero() -> None:
    m = rules.ci_pass_rate(_ci(1, 1), NOW)
    assert m.value is None and "needs 3" in (m.reason or "")
    assert rules.ci_duration([], NOW).value is None


def test_unfinished_cancelled_and_old_runs_are_ignored() -> None:
    old = {**_ci(1, 0)[0], "created_at": (NOW - timedelta(days=30)).isoformat()}
    running = {**_ci(1, 0)[0], "status": "in_progress", "conclusion": ""}
    cancelled = {**_ci(1, 0)[0], "conclusion": "cancelled"}
    assert rules.ci_pass_rate([old, running, cancelled], NOW).samples == 0


def test_changes_with_tests_counts_only_merged_code_changes() -> None:
    runs = [
        _run(["src/a.py", "tests/test_a.py"]), _run(["src/b.py"]), _run(["src/c.py", "tests/t.py"]),
        _run(["docs/readme.md"]), _run(["src/d.py"], merged=False),
    ]  # fmt: skip
    m = rules.changes_with_tests(runs, NOW)
    assert m.samples == 3 and m.value == round(100 * 2 / 3, 1)


def test_rework_rate() -> None:
    runs = [_run(["a.py"], rounds=0), _run(["b.py"], rounds=2), _run(["c.py"], merged=False)]
    m = rules.rework_rate(runs, NOW)
    assert (m.samples, m.value) == (3, round(100 / 3, 1))


def test_a_kpi_without_a_source_is_not_measured_and_one_failure_stops_no_other() -> None:
    defs = default_defs(T, "demo")
    from minions.kpis.model import CATALOGUE, KpiDef

    defs.append(KpiDef(tenant_id=T, project="demo", key="defect_rate",
                       label=CATALOGUE["defect_rate"][0], unit="per PR", good="down"))  # fmt: skip

    def broken() -> list[dict[str, Any]]:
        raise RuntimeError("GitHub is down")

    vals = {v.key: v for v in compute_project(defs, ci_runs=broken, runs=[], now=NOW)}
    assert vals["ci_pass_rate"].value is None and "RuntimeError" in (
        vals["ci_pass_rate"].reason or ""
    )
    assert "no source" in (vals["defect_rate"].reason or "")
    assert vals["rework_rate"].reason and "needs 3" in vals["rework_rate"].reason


def test_computed_daily_stamped_and_stale_when_it_stops(tmp_path: Path) -> None:
    store = KpiStore(tmp_path / "k.json")
    calls: list[str] = []

    def ci_for(t: str, p: str) -> Any:
        calls.append(p)
        return lambda: _ci(4, 0)

    done = compute_due(
        [(T, "demo")], store=store, ci_runs_for=ci_for, runs_for=lambda t, p: [], now=NOW
    )
    assert done == [(T, "demo")] and store.computed_at(T, "demo") == NOW
    assert not is_stale(store.computed_at(T, "demo"), NOW + timedelta(hours=30))
    assert is_stale(store.computed_at(T, "demo"), NOW + timedelta(hours=37))
    # not again within the gap; again after it, even if nothing changed
    assert not compute_due([(T, "demo")], store=store, ci_runs_for=ci_for,
                           runs_for=lambda t, p: [], now=NOW + MIN_GAP - timedelta(minutes=1))  # fmt: skip
    later = NOW + MIN_GAP
    assert compute_due([(T, "demo")], store=store, ci_runs_for=ci_for,
                       runs_for=lambda t, p: [], now=later)  # fmt: skip
    assert store.computed_at(T, "demo") == later
    values = store.values_since(T, "demo", NOW.date())
    assert {v.key for v in values} == {
        "ci_pass_rate",
        "ci_duration",
        "changes_with_tests",
        "rework_rate",
    }


def test_one_failing_project_does_not_stop_the_next(tmp_path: Path) -> None:
    store = KpiStore(tmp_path / "k.json")

    def ci_for(t: str, p: str) -> Any:
        if p == "bad":
            raise RuntimeError("boom")
        return lambda: _ci(4, 0)

    done = compute_due([(T, "bad"), (T, "ok")], store=store, ci_runs_for=ci_for,
                       runs_for=lambda t, p: [], now=NOW)  # fmt: skip
    assert done == [(T, "ok")] and store.computed_at(T, "bad") is None


def test_defs_are_kept_not_reset_and_tenants_are_apart(tmp_path: Path) -> None:
    store = KpiStore(tmp_path / "k.json")
    store.ensure_defs(default_defs(T, "demo"))
    d = store.defs(T, "demo")[0]
    d.target = 90.0
    store.ensure_defs([d.model_copy(update={"target": None})] + default_defs("2" * 36, "demo"))
    assert [x.target for x in store.defs(T, "demo") if x.key == d.key] == [None]
    assert len(store.defs(T, "demo")) == 4 and len(store.defs("2" * 36, "demo")) == 4


def test_outcome_kpis_follow_the_owners_targets(tmp_path: Path) -> None:
    from minions.kpis.outcomes import outcome_key, sync_outcome_defs

    store = KpiStore(tmp_path / "k.json")
    assert sync_outcome_defs(store, T, "demo", ["100 signups", "Ship the beta"]) == (2, 0)
    assert sync_outcome_defs(store, T, "demo", ["100  Signups", "Ship the beta"]) == (
        0,
        0,
    )  # same words
    defs = {d.key: d for d in store.defs(T, "demo")}
    k1 = outcome_key("100 signups")
    assert defs[k1].kind == "outcome" and defs[k1].source == "owner_reported" and defs[k1].active

    # a removed target switches its KPI off and keeps it; it comes back with the target
    assert sync_outcome_defs(store, T, "demo", ["Ship the beta"]) == (0, 1)
    assert not {d.key: d for d in store.defs(T, "demo")}[k1].active
    assert sync_outcome_defs(store, T, "demo", ["100 signups", "Ship the beta"]) == (0, 1)
    assert {d.key: d for d in store.defs(T, "demo")}[k1].active


def test_a_kpi_the_owner_turned_off_stays_off_and_outcomes_are_never_computed(
    tmp_path: Path,
) -> None:
    from minions.kpis.outcomes import outcome_key, sync_outcome_defs

    store = KpiStore(tmp_path / "k.json")
    sync_outcome_defs(store, T, "demo", ["100 signups"])
    k1 = outcome_key("100 signups")
    d = next(x for x in store.defs(T, "demo") if x.key == k1)
    # the web route marks an owner's edit with set_by = "owner"
    store._write(
        store._load().model_copy(
            update={"defs": [d.model_copy(update={"active": False, "set_by": "owner"})]}
        )
    )
    assert sync_outcome_defs(store, T, "demo", ["100 signups"]) == (0, 0)
    assert not store.defs(T, "demo")[0].active

    store.set_active(T, "demo", k1, True)
    vals = compute_project(store.defs(T, "demo"), ci_runs=lambda: [], runs=[], now=NOW)
    assert vals == []  # reported by the owner, never computed
