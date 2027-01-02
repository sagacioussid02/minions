"""Sprint cadence core: logical windows, carry-over references, KPI snapshot."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from minions.cadence import (
    CarryState,
    Disposition,
    FloorResult,
    KpiResponse,
    SnapshotItem,
    build_snapshot,
    decide_start,
    may_handoff,
    missing_responses,
    needs_response,
    next_window,
    references_at_close,
)
from minions.cadence.carryover import OpenItem
from minions.cadence.snapshot import repeat_carriers
from minions.cadence.windows import first_window

T0 = datetime(2027, 1, 2, 10, 0, tzinfo=UTC)


# ---- windows ---------------------------------------------------------------------


def test_windows_chain_and_cadence_change_applies_next_window_only() -> None:
    w0 = first_window(T0, 1, "v1")
    w1 = next_window(w0, 1, "v1")
    w2 = next_window(w1, 1, "v1")
    w3 = next_window(w2, 1, "v1")  # cadence edited to 168h during w3
    w4 = next_window(w3, 168, "v2")
    assert w3.end - w3.start == timedelta(hours=1)
    assert w4.start == w3.end
    assert w4.end - w4.start == timedelta(hours=168)


def test_approved_within_window_starts_with_real_time() -> None:
    w = first_window(T0, 1, "v1")
    pending = decide_start(w, T0, plan_authorized=False)
    assert pending.disposition is Disposition.PENDING and pending.reason == "waiting_on_owner"
    started = decide_start(w, T0 + timedelta(minutes=15), plan_authorized=True)
    assert started.disposition is Disposition.STARTED
    assert started.delay == timedelta(minutes=15)
    assert w.end == T0 + timedelta(hours=1)


def test_no_approval_by_end_is_missed_and_never_reopens() -> None:
    w = first_window(T0, 1, "v1")
    missed = decide_start(w, T0 + timedelta(hours=1), plan_authorized=False)
    assert missed.disposition is Disposition.MISSED
    again = decide_start(
        w, T0 + timedelta(hours=1, minutes=5), plan_authorized=True, current=Disposition.MISSED
    )
    assert again.disposition is Disposition.MISSED


def test_late_visit_after_short_window_never_starts_expired_work() -> None:
    w = first_window(T0, 1, "v1")
    late = decide_start(w, T0 + timedelta(hours=3), plan_authorized=True)
    assert late.disposition is Disposition.MISSED and late.actual_start is None


def test_late_visit_inside_long_window_starts() -> None:
    w = first_window(T0, 168, "v1")
    late = decide_start(w, T0 + timedelta(hours=2), plan_authorized=True)
    assert late.disposition is Disposition.STARTED and late.delay == timedelta(hours=2)


def test_started_is_final() -> None:
    w = first_window(T0, 1, "v1")
    d = decide_start(
        w, T0 + timedelta(minutes=5), plan_authorized=False, current=Disposition.STARTED
    )
    assert d.disposition is Disposition.STARTED


def test_invalid_window_rejected() -> None:
    with pytest.raises(ValueError):
        first_window(T0, 0, "v1")


# ---- carry-over --------------------------------------------------------------------


def test_references_at_close_dedupe_and_skip_finished() -> None:
    items = [
        OpenItem("w1", "engineer@p#1", False),
        OpenItem("w1", "engineer@p#1", False),
        OpenItem("w2", None, True),
    ]
    refs = references_at_close("t", "p", 6, items)
    assert [r.work_id for r in refs] == ["w1"]
    assert refs[0].seat == "engineer@p#1"


def test_handoff_needs_started_target_and_terminal_claim() -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("w1", None, False)])
    assert not may_handoff(ref, target_started=False, old_claim_terminal=True)
    assert not may_handoff(ref, target_started=True, old_claim_terminal=False)
    assert may_handoff(ref, target_started=True, old_claim_terminal=True)


def test_fulfilled_reference_never_reruns() -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("w1", None, False)])
    done = ref.fulfilled()
    assert done.state is CarryState.FULFILLED
    assert not may_handoff(done, target_started=True, old_claim_terminal=True)


def test_drop_needs_a_reason() -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("w1", None, False)])
    with pytest.raises(ValueError):
        ref.dropped("  ")
    assert ref.dropped("superseded by #70").reason == "superseded by #70"


# ---- KPI snapshot ----------------------------------------------------------------------


def _snap(ci: float | None, carried_seat: str = "engineer@p#2", window: int = 6):  # type: ignore[no-untyped-def]
    return build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=window,
        cutoff_evidence="ev-1",
        floor=FloorResult(crew_ready=2, merged=2, waiting_on_owner=0, target=2, verdict="met"),
        kpi_defs=[
            ("ci_pass_rate", 90.0, "up"),
            ("ci_duration", 10.0, "down"),
            ("rework_rate", 20.0, "down"),
        ],
        kpi_values={"ci_pass_rate": ci, "ci_duration": 8.0, "rework_rate": 10.0},
        items=[
            SnapshotItem("w1", "engineer@p#1", "finished"),
            SnapshotItem("w2", "engineer@p#1", "finished"),
            SnapshotItem("w3", carried_seat, "carried"),
        ],
    )


def test_snapshot_records_both_sets_counts_and_seats() -> None:
    s = _snap(70.0)
    assert (s.planned, s.finished, s.carried, s.dropped) == (3, 2, 1, 0)
    by = {r.seat: r for r in s.seats}
    assert by["engineer@p#2"].carried == 1 and by["engineer@p#1"].finished == 2
    assert [r.key for r in s.kpis if r.met is False] == ["ci_pass_rate"]


def test_unreadable_kpi_is_unknown_not_zero_or_met() -> None:
    s = _snap(None)
    row = next(r for r in s.kpis if r.key == "ci_pass_rate")
    assert row.unknown and row.met is None
    assert "ci_pass_rate" in needs_response(s)


def test_plan_must_answer_every_missed_kpi() -> None:
    s = _snap(70.0)
    assert missing_responses(s, []) == ["ci_pass_rate"]
    assert missing_responses(s, [KpiResponse("ci_pass_rate", "no change")]) == ["ci_pass_rate"]
    assert (
        missing_responses(s, [KpiResponse("ci_pass_rate", "no change", "flake fixed upstream")])
        == []
    )
    assert (
        missing_responses(s, [KpiResponse("ci_pass_rate", "add retry-free test isolation item")])
        == []
    )


def test_below_floor_needs_a_response() -> None:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=1,
        cutoff_evidence="e",
        floor=FloorResult(0, 0, 1, 2, "below_floor"),
        kpi_defs=[],
        kpi_values={},
        items=[],
    )
    assert needs_response(s) == ["delivery_floor"]


def test_seat_that_carried_twice_is_named() -> None:
    hist = [_snap(95.0, window=5), _snap(95.0, window=6)]
    assert repeat_carriers(hist) == ["engineer@p#2"]
