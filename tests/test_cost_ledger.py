"""Canonical ledger tests (PR 5 task 5): estimate/final/correction
semantics, entry identity, and the named week boundary."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.cost import (
    CostEntry,
    append_correction,
    append_entry,
    canonical_total,
    cost_by_project,
    effective_entries,
    read_log,
    week_start_utc,
)


def _entry(cost: float, **kw) -> CostEntry:
    base = {
        "timestamp": datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        "project": "p",
        "decision_id": "d1",
        "role": "engineer",
        "model": "m",
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_usd": cost,
    }
    base.update(kw)
    return CostEntry(**base)


def test_estimate_replaced_by_final_never_double_counts() -> None:
    est = _entry(1.00, entry_id="e1", kind="estimate")
    fin = _entry(1.40, entry_id="e2", kind="final", supersedes="e1")
    assert canonical_total([est, fin]) == 1.40
    # An estimate with no final yet is the only figure — it counts.
    assert canonical_total([est]) == 1.00
    # A final that supersedes nothing changes nothing.
    assert canonical_total([fin]) == 1.40


def test_correction_is_a_new_entry_and_totals_reconcile() -> None:
    fin = _entry(2.00, entry_id="e1")
    corr = _entry(-0.50, entry_id="e2", kind="correction", corrects="e1")
    assert canonical_total([fin, corr]) == 1.50
    assert len(effective_entries([fin, corr])) == 2  # nothing edited away


def test_append_assigns_entry_identity_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "cost.jsonl"
    append_entry(_entry(1.0), path=path)
    append_entry(_entry(3.0, kind="estimate"), path=path)
    rows = read_log(path)
    assert all(r.entry_id for r in rows)
    assert rows[0].kind == "final"
    assert rows[1].kind == "estimate"


def test_append_correction_links_and_counts(tmp_path: Path) -> None:
    path = tmp_path / "cost.jsonl"
    original = _entry(2.0, entry_id="orig-1")
    append_entry(original, path=path)
    correction = append_correction(original, -0.25, path=path)
    assert correction.kind == "correction"
    assert correction.corrects == "orig-1"
    rows = read_log(path)
    assert canonical_total(rows) == 1.75
    assert cost_by_project(path=path)["p"] == 1.75


def test_retries_are_separate_entries_under_one_run() -> None:
    a = _entry(0.30, entry_id="r1", run_id="run-9")
    b = _entry(0.30, entry_id="r2", run_id="run-9")
    assert canonical_total([a, b]) == 0.60


def test_week_boundary_is_monday_0000_utc() -> None:
    wed = datetime(2026, 12, 23, 15, 30, tzinfo=UTC)  # a Wednesday
    assert week_start_utc(wed) == datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
    mon = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
    assert week_start_utc(mon) == mon
    sun = datetime(2026, 12, 27, 23, 59, tzinfo=UTC)
    assert week_start_utc(sun) == datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
    _ = timedelta  # (imported for readability of the window arithmetic)
