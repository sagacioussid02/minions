"""Sprint cadence core: windows and receipts, scoped carry-over, KPI snapshot.

Includes the K1 red-team cases: replay keeps the stored receipt, no default
owner blame, scoped carry lineage and handoff proofs, verified and finite KPI
rows, bound typed responses, and scoped repeat carriers.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone

import pytest

from minions.cadence import (
    CarryState,
    Disposition,
    FloorResult,
    HandoffProof,
    KpiDefinition,
    KpiReading,
    KpiResponse,
    KpiSnapshot,
    KpiState,
    LogicalWindow,
    MissReason,
    NoChangeReason,
    OpenItem,
    PlanAuthorization,
    SnapshotItem,
    build_snapshot,
    decide_start,
    first_window,
    may_handoff,
    missing_responses,
    needs_response,
    next_window,
    references_at_close,
    repeat_carriers,
)

T0 = datetime(2027, 1, 2, 10, 0, tzinfo=UTC)


def _w(hours: int = 1) -> LogicalWindow:
    return first_window("t", "p", T0, hours, "v1")


def _auth(w: LogicalWindow, rev: str = "plan-r1") -> PlanAuthorization:
    return PlanAuthorization(w.key, rev, 1)


# ---- windows ---------------------------------------------------------------------


def test_windows_chain_and_cadence_change_applies_next_window_only() -> None:
    w3 = next_window(next_window(next_window(_w(), 1, "v1"), 1, "v1"), 1, "v1")
    w4 = next_window(w3, 168, "v2")
    assert w3.end - w3.start == timedelta(hours=1)
    assert w4.start == w3.end and w4.end - w4.start == timedelta(hours=168)


@pytest.mark.parametrize(
    "kw",
    [
        {"start": datetime(2027, 1, 2, 10)},  # naive
        {"start": T0.astimezone(timezone(timedelta(hours=-7)))},  # not UTC
        {"end": T0 + timedelta(hours=1)},  # claims 168h, is 1h
        {"index": -1},
        {"cadence_version": " "},
        {"tenant_id": ""},
    ],
)
def test_invalid_window_rejected(kw: dict[str, object]) -> None:
    base: dict[str, object] = {
        "tenant_id": "t",
        "project_id": "p",
        "index": 0,
        "start": T0,
        "end": T0 + timedelta(hours=168),
        "cadence_hours": 168,
        "cadence_version": "v1",
    }
    base.update(kw)
    if "start" in kw and "end" not in kw:
        base["end"] = base["start"] + timedelta(hours=168)  # type: ignore[operator]
    with pytest.raises(ValueError):
        LogicalWindow(**base)  # type: ignore[arg-type]


def test_approved_within_window_starts_with_real_time() -> None:
    w = _w()
    pending = decide_start(w, T0, authorization=None, miss_reason=MissReason.WAITING_ON_OWNER)
    assert pending.disposition is Disposition.PENDING and pending.receipt is None
    d = decide_start(w, T0 + timedelta(minutes=15), authorization=_auth(w))
    assert d.transitioned and d.receipt is not None
    assert d.receipt.delay == timedelta(minutes=15) and d.receipt.plan_revision == "plan-r1"


def test_replay_returns_the_stored_receipt_unchanged() -> None:
    w = _w()
    first = decide_start(w, T0 + timedelta(minutes=15), authorization=_auth(w))
    assert first.receipt is not None
    again = decide_start(w, T0 + timedelta(minutes=40), authorization=None, prior=first.receipt)
    assert again.receipt == first.receipt and not again.transitioned
    assert again.receipt.actual_start == T0 + timedelta(minutes=15)


def test_receipt_of_another_window_is_refused() -> None:
    w = _w()
    r = decide_start(w, T0 + timedelta(minutes=5), authorization=_auth(w)).receipt
    with pytest.raises(ValueError):
        decide_start(next_window(w, 1, "v1"), T0 + timedelta(hours=1), authorization=None, prior=r)


def test_missed_reason_comes_from_evidence_not_a_default() -> None:
    w = _w()
    plain = decide_start(w, T0 + timedelta(hours=1), authorization=None)
    assert plain.receipt is not None and plain.receipt.miss_reason is MissReason.UNKNOWN
    owner = decide_start(
        w, T0 + timedelta(hours=1), authorization=None, miss_reason=MissReason.WAITING_ON_OWNER
    )
    assert owner.receipt is not None and owner.receipt.miss_reason is MissReason.WAITING_ON_OWNER


def test_authorized_but_expired_never_blames_the_owner_or_starts() -> None:
    w = _w()
    d = decide_start(
        w, T0 + timedelta(hours=3), authorization=_auth(w), miss_reason=MissReason.WAITING_ON_OWNER
    )
    assert d.disposition is Disposition.MISSED and d.receipt is not None
    assert d.receipt.miss_reason is MissReason.EXPIRED_BEFORE_START
    assert d.receipt.actual_start is None


def test_authorization_for_another_window_does_not_start() -> None:
    w = _w()
    other = PlanAuthorization(next_window(w, 1, "v1").key, "r", 1)
    d = decide_start(w, T0 + timedelta(minutes=5), authorization=other)
    assert d.disposition is Disposition.PENDING


def test_late_visit_inside_long_window_starts() -> None:
    w = _w(168)
    d = decide_start(w, T0 + timedelta(hours=2), authorization=_auth(w))
    assert d.receipt is not None and d.receipt.delay == timedelta(hours=2)


# ---- carry-over --------------------------------------------------------------------


def test_references_at_close_dedupe_and_skip_finished() -> None:
    items = [
        OpenItem("r", "w1", "engineer@p#1", False),
        OpenItem("r", "w1", "engineer@p#1", False),
        OpenItem("r", "w2", None, True),
    ]
    out = references_at_close("t", "p", 6, items)
    assert [r.work_id for r in out.refs] == ["w1"] and out.conflicts == ()


@pytest.mark.parametrize(
    ("items", "why"),
    [
        ([OpenItem("r", "w1", "s1", False), OpenItem("r", "w1", "s1", True)], "finished and"),
        ([OpenItem("r", "w1", "s1", False), OpenItem("r", "w1", "s2", False)], "seats"),
        ([OpenItem("r", "w1", "s1", None)], "unreadable"),
    ],
)
def test_conflicting_or_unreadable_state_makes_no_reference(
    items: list[OpenItem], why: str
) -> None:
    out = references_at_close("t", "p", 6, items)
    assert out.refs == () and why in out.conflicts[0].reason


def test_same_work_id_in_two_repos_is_two_references() -> None:
    out = references_at_close(
        "t", "p", 6, [OpenItem("a", "w1", None, False), OpenItem("b", "w1", None, False)]
    )
    assert [r.repo_id for r in out.refs] == ["a", "b"]


def _proof(**kw: object) -> HandoffProof:
    base = {
        "tenant_id": "t",
        "project_id": "p",
        "repo_id": "r",
        "target_window": 7,
        "target_started": True,
        "old_claim_work_id": "w1",
        "old_claim_window": 6,
        "old_claim_terminal": True,
    }
    base.update(kw)
    return HandoffProof(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kw",
    [
        {"target_started": False},
        {"old_claim_terminal": False},
        {"tenant_id": "other"},
        {"project_id": "other"},
        {"repo_id": "other"},
        {"target_window": 6},
        {"old_claim_work_id": "w9"},
        {"old_claim_window": 5},
    ],
)
def test_handoff_refuses_a_wrong_proof(kw: dict[str, object]) -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("r", "w1", None, False)]).refs
    assert may_handoff(ref, _proof())
    assert not may_handoff(ref, _proof(**kw))


def test_terminal_references_never_hand_off_again() -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("r", "w1", None, False)]).refs
    for done in (ref.fulfilled(), ref.handed_off(), ref.dropped("superseded")):
        assert not may_handoff(done, _proof())
    assert ref.fulfilled().state is CarryState.FULFILLED


def test_drop_needs_a_reason() -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("r", "w1", None, False)]).refs
    with pytest.raises(ValueError):
        ref.dropped("  ")


# ---- KPI snapshot ----------------------------------------------------------------------

DEFS = [
    KpiDefinition("ci_pass_rate", "v1", 90.0, "up", "%", 3),
    KpiDefinition("ci_duration", "v1", 10.0, "down", "min", 3),
    KpiDefinition("rework_rate", "v1", 20.0, "down", "%", 1),
]
FLOOR = FloorResult("crew_ready", 2, 2, 0, 2, "met", ready_prs=("r#1", "r#2"))


def _reads(ci: float | None = 95.0, samples: int = 5) -> dict[str, KpiReading]:
    return {
        "ci_pass_rate": KpiReading("ci_pass_rate", ci, samples, ("run1",)),
        "ci_duration": KpiReading("ci_duration", 8.0, 5),
        "rework_rate": KpiReading("rework_rate", 10.0, 2),
    }


def _items(seat2: str = "engineer@p#2", blockers: tuple[str, ...] = ()) -> list[SnapshotItem]:
    return [
        SnapshotItem("w1", "finished", "seat", "engineer@p#1"),
        SnapshotItem("w2", "finished", "seat", "engineer@p#1"),
        SnapshotItem("w3", "carried", "seat", seat2, blockers=blockers),
    ]


def _snap(
    reads: dict[str, KpiReading] | None = None,
    *,
    window: int = 6,
    tenant: str = "t",
    evidence: str = "ev-1",
    items: list[SnapshotItem] | None = None,
    defs: list[KpiDefinition] | None = None,
    reconstructed: bool = True,
) -> KpiSnapshot:
    return build_snapshot(
        tenant_id=tenant,
        project_id="p",
        window_index=window,
        cutoff_evidence=evidence,
        floor=FLOOR,
        definitions=defs if defs is not None else DEFS,
        readings=reads if reads is not None else _reads(),
        items=items if items is not None else _items(),
        reconstructed=reconstructed,
    )


def _state(s: KpiSnapshot, key: str) -> KpiState:
    return next(r.state for r in s.kpis if r.key == key)


def test_snapshot_records_floor_kpis_counts_and_seats() -> None:
    s = _snap(_reads(70.0))
    assert (s.planned, s.finished, s.carried, s.dropped) == (3, 2, 1, 0)
    assert s.floor.ready_prs == ("r#1", "r#2") and s.floor.basis == "crew_ready"
    assert _state(s, "ci_pass_rate") is KpiState.MISSED and s.snapshot_id


def test_duplicate_item_counted_once_and_conflicts_refused() -> None:
    s = _snap(items=[*_items(), _items()[0]])
    assert s.planned == 3
    with pytest.raises(ValueError):
        _snap(items=[*_items(), SnapshotItem("w1", "carried", "seat", "engineer@p#1")])


@pytest.mark.parametrize(("evidence", "reconstructed"), [("", True), ("ev", False)])
def test_unverified_snapshot_meets_nothing(evidence: str, reconstructed: bool) -> None:
    s = _snap(evidence=evidence, reconstructed=reconstructed)
    assert not s.verified and s.floor.verdict == "unknown"
    assert {r.state for r in s.kpis} == {KpiState.UNVERIFIED}
    assert needs_response(s)[0] == "delivery_floor" and "ci_pass_rate" in needs_response(s)


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan])
def test_nonfinite_value_is_unknown(value: float) -> None:
    assert _state(_snap(_reads(value)), "ci_pass_rate") is KpiState.UNKNOWN


def test_invalid_direction_is_unknown() -> None:
    defs = [KpiDefinition("ci_pass_rate", "v1", 90.0, "typo", "%", 3)]
    assert _state(_snap(defs=defs), "ci_pass_rate") is KpiState.UNKNOWN


def test_conflicting_definitions_for_one_key_are_one_unknown_row() -> None:
    defs = [
        KpiDefinition("ci_pass_rate", "v1", 90.0, "up"),
        KpiDefinition("ci_pass_rate", "v2", 50.0, "up"),
    ]
    s = _snap(defs=defs)
    assert [(r.key, r.state) for r in s.kpis] == [("ci_pass_rate", KpiState.UNKNOWN)]


def test_row_states_are_exclusive() -> None:
    defs = [
        KpiDefinition("a", "v1", None, "up"),
        KpiDefinition("b", "v1", 1.0, "up", active=False),
        KpiDefinition("c", "v1", 1.0, "up", min_samples=3),
        KpiDefinition("d", "v1", 1.0, "up"),
        KpiDefinition("z", "v1", 0.0, "down"),
    ]
    reads = {
        "a": KpiReading("a", 5.0, 1),
        "b": KpiReading("b", 5.0, 1),
        "c": KpiReading("c", 5.0, 2),
        "z": KpiReading("z", 0.0, 4),
    }
    s = _snap(reads, defs=defs)
    got = {r.key: r.state for r in s.kpis}
    assert got == {
        "a": KpiState.NO_TARGET,
        "b": KpiState.INACTIVE,
        "c": KpiState.INSUFFICIENT_SAMPLES,
        "d": KpiState.UNKNOWN,
        "z": KpiState.MET,  # a measured zero is judged like any value
    }


def test_owner_report_without_as_of_is_unknown() -> None:
    reads = _reads()
    reads["rework_rate"] = KpiReading("rework_rate", 5.0, 1, source="owner_reported")
    assert _state(_snap(reads), "rework_rate") is KpiState.UNKNOWN


def test_unassigned_is_not_a_seat() -> None:
    s = _snap(
        items=[
            SnapshotItem("w1", "carried", "unassigned"),
            SnapshotItem("w2", "carried", "unknown"),
        ]
    )
    assert s.seats == () and dict(s.unowned) == {"unassigned": 1, "unknown": 1}


# ---- responses -----------------------------------------------------------------------------


def _resp(s: KpiSnapshot, **kw: object) -> KpiResponse:
    base = {
        "tenant_id": s.tenant_id,
        "project_id": s.project_id,
        "window_index": s.window_index,
        "snapshot_id": s.snapshot_id,
        "key": "ci_pass_rate",
        "definition_version": "v1",
        "kind": "change",
        "target": "item:fix-flaky-suite",
    }
    base.update(kw)
    return KpiResponse(**base)  # type: ignore[arg-type]


def test_plan_must_answer_every_missed_kpi_with_a_typed_response() -> None:
    s = _snap(_reads(70.0))
    assert missing_responses(s, []) == ["ci_pass_rate"]
    assert missing_responses(s, [_resp(s)]) == []
    assert missing_responses(s, [_resp(s, target="yes")]) == ["ci_pass_rate"]
    assert missing_responses(s, [_resp(s, kind="no_change", target="")]) == ["ci_pass_rate"]
    ok = _resp(s, kind="no_change", target="", reason=NoChangeReason.OUTSIDE_CREW_CONTROL)
    assert missing_responses(s, [ok]) == []


def test_evidence_response_only_for_unknown_kinds() -> None:
    missed = _snap(_reads(70.0))
    assert missing_responses(
        missed, [_resp(missed, kind="evidence", target="step:restore-ci")]
    ) == ["ci_pass_rate"]
    unknown = _snap(_reads(None, 0))
    assert (
        missing_responses(unknown, [_resp(unknown, kind="evidence", target="step:restore-ci")])
        == []
    )


def test_response_from_another_window_or_version_does_not_count() -> None:
    w6 = _snap(_reads(70.0), window=6)
    w7 = _snap(_reads(70.0), window=7)
    assert missing_responses(w7, [_resp(w6)]) == ["ci_pass_rate"]
    assert missing_responses(w7, [_resp(w7, definition_version="v0")]) == ["ci_pass_rate"]


# ---- repeat carriers ---------------------------------------------------------------------


def test_seat_that_carried_in_two_windows_is_named_with_blockers() -> None:
    hist = [_snap(window=5, items=_items(blockers=("ci_failure",))), _snap(window=6)]
    (rc,) = repeat_carriers("t", "p", hist)
    assert rc.seat == "engineer@p#2" and rc.windows == (5, 6) and not rc.owner_held


def test_same_snapshot_twice_or_other_tenant_is_not_a_repeat() -> None:
    s = _snap()
    assert repeat_carriers("t", "p", [s, s]) == []
    assert repeat_carriers("t", "p", [s, _snap(window=7, tenant="other")]) == []


def test_owner_held_repeat_is_flagged_as_owner_held() -> None:
    hist = [_snap(window=w, items=_items(blockers=("owner_hold",))) for w in (5, 6)]
    (rc,) = repeat_carriers("t", "p", hist)
    assert rc.owner_held


def test_unverified_windows_do_not_count() -> None:
    hist = [_snap(window=5, evidence=""), _snap(window=6)]
    assert repeat_carriers("t", "p", hist) == []
