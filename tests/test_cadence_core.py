"""Sprint cadence core: windows and receipts, scoped carry-over, KPI snapshot.

Includes the K1 red-team cases: replay keeps the stored receipt, no default
owner blame, scoped carry lineage and handoff proofs, verified and finite KPI
rows, bound typed responses, and scoped repeat carriers.
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from minions.cadence import (
    CarryState,
    CutoffReceipt,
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
    ProposedPlan,
    ResponseKind,
    SnapshotItem,
    build_snapshot,
    decide_start,
    definition_conflicts,
    first_window,
    floor_scope,
    may_handoff,
    missing_responses,
    needs_response,
    next_window,
    references_at_close,
    repeat_carriers,
)

T0 = datetime(2027, 1, 2, 10, 0, tzinfo=UTC)
CUTOFF = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)


def _w(hours: int = 1) -> LogicalWindow:
    return first_window("t", "p", T0, hours, "v1")


def _auth(w: LogicalWindow, rev: str = "plan-r1") -> PlanAuthorization:
    return PlanAuthorization(w.key, w.digest, rev, 1)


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
    nw = next_window(w, 1, "v1")
    other = PlanAuthorization(nw.key, nw.digest, "r", 1)
    d = decide_start(w, T0 + timedelta(minutes=5), authorization=other)
    assert d.disposition is Disposition.PENDING


def test_late_visit_inside_long_window_starts() -> None:
    w = _w(168)
    d = decide_start(w, T0 + timedelta(hours=2), authorization=_auth(w))
    assert d.receipt is not None and d.receipt.delay == timedelta(hours=2)


# ---- carry-over --------------------------------------------------------------------


def test_references_at_close_dedupe_and_skip_finished() -> None:
    items = [
        OpenItem("r", "w1", "engineer@p#1", False, "c1"),
        OpenItem("r", "w1", "engineer@p#1", False, "c1"),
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
        "t",
        "p",
        6,
        [OpenItem("a", "w1", None, False, "ca"), OpenItem("b", "w1", None, False, "cb")],
    )
    assert [r.repo_id for r in out.refs] == ["a", "b"]


def _proof(**kw: object) -> HandoffProof:
    base = {
        "tenant_id": "t",
        "project_id": "p",
        "repo_id": "r",
        "target_window": 7,
        "target_started": True,
        "old_claim_id": "c1",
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
        {"old_claim_id": "c-other"},
    ],
)
def test_handoff_refuses_a_wrong_proof(kw: dict[str, object]) -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("r", "w1", None, False, "c1")]).refs
    assert may_handoff(ref, _proof())
    assert not may_handoff(ref, _proof(**kw))


def test_terminal_references_never_hand_off_again() -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("r", "w1", None, False, "c1")]).refs
    for done in (ref.fulfilled(), ref.handed_off(), ref.dropped("superseded")):
        assert not may_handoff(done, _proof())
    assert ref.fulfilled().state is CarryState.FULFILLED


def test_drop_needs_a_reason() -> None:
    (ref,) = references_at_close("t", "p", 6, [OpenItem("r", "w1", None, False, "c1")]).refs
    with pytest.raises(ValueError):
        ref.dropped("  ")


# ---- KPI snapshot ----------------------------------------------------------------------

DEFS = [
    KpiDefinition("ci_pass_rate", "v1", 90.0, "up", "%", 3),
    KpiDefinition("ci_duration", "v1", 10.0, "down", "min", 3),
    KpiDefinition("rework_rate", "v1", 20.0, "down", "%", 1),
]
FLOOR = FloorResult(
    "crew_ready", 2, 2, 0, 2, "met", ready_prs=("r#1", "r#2"), merged_prs=("r#1", "r#2")
)


def _cut(
    tenant: str = "t",
    window: int = 6,
    *,
    cutoff_at: datetime = CUTOFF,
    watermark: str = "wm-1",
    evidence: tuple[str, ...] = ("ev-1",),
) -> CutoffReceipt:
    return CutoffReceipt(
        tenant, "p", window, CUTOFF - timedelta(days=7), CUTOFF, cutoff_at, watermark, evidence
    )


CUT = _cut()


def _rd(
    key: str,
    value: float | None,
    samples: int,
    *,
    version: str = "v1",
    source: str = "computed",
    as_of: str = "",
    evidence: tuple[str, ...] | None = None,
    producer: str = "",
) -> KpiReading:
    ev = evidence if evidence is not None else tuple(f"{key}-run{i}" for i in range(samples))
    return KpiReading(
        "t",
        "p",
        6,
        CUT.receipt_id,
        key,
        version,
        value,
        samples,
        ev,
        source,
        as_of,
        producer=producer,
    )


def _reads(ci: float | None = 95.0, samples: int = 5) -> dict[str, KpiReading]:
    return {
        "ci_pass_rate": _rd("ci_pass_rate", ci, samples),
        "ci_duration": _rd("ci_duration", 8.0, 5),
        "rework_rate": _rd("rework_rate", 10.0, 2),
    }


def _items(seat2: str = "engineer@p#2", blockers: tuple[str, ...] = ()) -> list[SnapshotItem]:
    return [
        SnapshotItem("w1", "finished", "seat", "engineer@p#1", assignment_receipt="roster-r1"),
        SnapshotItem("w2", "finished", "seat", "engineer@p#1", assignment_receipt="roster-r1"),
        SnapshotItem(
            "w3", "carried", "seat", seat2, blockers=blockers, assignment_receipt="roster-r1"
        ),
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
    cut = _cut(tenant, window, evidence=(evidence,) if evidence else ())
    use = defs if defs is not None else DEFS
    by_key = {d.key: d for d in use}

    def digest(r: KpiReading) -> str:
        # an unset digest takes the definition the test passes, so a test
        # can still pin a reading to another (older) definition on purpose
        d = by_key.get(r.key)
        return r.definition_digest or (d.digest if d else "")

    bound = {
        k: replace(
            r,
            tenant_id=tenant,
            window_index=window,
            cutoff_receipt=cut.receipt_id,
            definition_digest=digest(r),
        )
        for k, r in (reads if reads is not None else _reads()).items()
    }
    return build_snapshot(
        tenant_id=tenant,
        project_id="p",
        window_index=window,
        cutoff=cut,
        floor=FLOOR,
        definitions=use,
        readings=bound,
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
        _snap(
            items=[
                *_items(),
                SnapshotItem(
                    "w1", "carried", "seat", "engineer@p#1", assignment_receipt="roster-r1"
                ),
            ]
        )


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
        "a": _rd("a", 5.0, 1),
        "b": _rd("b", 5.0, 1),
        "c": _rd("c", 5.0, 2),
        "z": _rd("z", 0.0, 4),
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
    reads["rework_rate"] = _rd("rework_rate", 5.0, 1, source="owner_reported")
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


PLAN = ProposedPlan("plan-r2", frozenset({"fix-flaky-suite"}), frozenset({"restore-ci"}))


def _resp(s: KpiSnapshot, **kw: object) -> KpiResponse:
    base: dict[str, object] = {
        "tenant_id": s.tenant_id,
        "project_id": s.project_id,
        "window_index": s.window_index,
        "snapshot_id": s.snapshot_id,
        "plan_revision": PLAN.revision,
        "key": "ci_pass_rate",
        "definition_digest": DEFS[0].digest,
        "kind": ResponseKind.CHANGE,
        "target": "item:fix-flaky-suite",
    }
    base.update(kw)
    return KpiResponse(**base)  # type: ignore[arg-type]


def test_plan_must_answer_every_missed_kpi_with_a_typed_response() -> None:
    s = _snap(_reads(70.0))
    assert missing_responses(s, PLAN, []) == ["ci_pass_rate"]
    assert missing_responses(s, PLAN, [_resp(s)]) == []
    ok = _resp(
        s, kind=ResponseKind.NO_CHANGE, target="", reason=NoChangeReason.OUTSIDE_CREW_CONTROL
    )
    assert missing_responses(s, PLAN, [ok]) == []


@pytest.mark.parametrize(
    "kw",
    [
        {"target": "yes"},
        {"target": "item:does-not-exist"},
        {"kind": "anything", "reason": "made_up"},
        {"kind": ResponseKind.NO_CHANGE, "target": ""},
        {"kind": ResponseKind.NO_CHANGE, "target": "", "reason": "made_up"},
        {"plan_revision": "plan-r1"},
        {"definition_digest": "v1"},
    ],
)
def test_invalid_responses_do_not_count(kw: dict[str, object]) -> None:
    s = _snap(_reads(70.0))
    assert missing_responses(s, PLAN, [_resp(s, **kw)]) == ["ci_pass_rate"]


def test_evidence_response_only_for_unknown_kinds() -> None:
    missed = _snap(_reads(70.0))
    ev = {"kind": ResponseKind.EVIDENCE, "target": "step:restore-ci"}
    assert missing_responses(missed, PLAN, [_resp(missed, **ev)]) == ["ci_pass_rate"]
    unknown = _snap(_reads(None, 0))
    assert missing_responses(unknown, PLAN, [_resp(unknown, **ev)]) == []


def test_response_from_another_window_does_not_count() -> None:
    w6 = _snap(_reads(70.0), window=6)
    w7 = _snap(_reads(70.0), window=7)
    assert missing_responses(w7, PLAN, [_resp(w6)]) == ["ci_pass_rate"]


def test_floor_response_is_scoped_to_the_floor() -> None:
    s = _snap(evidence="")
    floor_resp = _resp(
        s,
        key="delivery_floor",
        definition_digest=floor_scope(s),
        kind=ResponseKind.EVIDENCE,
        target="step:restore-ci",
    )
    assert "delivery_floor" not in missing_responses(s, PLAN, [floor_resp])
    assert "delivery_floor" in missing_responses(
        s, PLAN, [replace(floor_resp, definition_digest="")]
    )


# ---- bound readings, floor integrity, ownership history ------------------------------


def test_reading_for_another_window_or_tenant_is_unknown() -> None:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=7,
        cutoff=_cut(window=7),
        floor=FLOOR,
        definitions=DEFS,
        readings=_reads(),  # bound to window 6
        items=_items(),
    )
    assert {r.state for r in s.kpis} == {KpiState.UNKNOWN}


@pytest.mark.parametrize(
    "reading",
    [
        _rd("ci_pass_rate", 95.0, 3, source="rolling"),
        _rd("ci_pass_rate", 95.0, 3, source="owner_reported", as_of="not-a-time"),
        _rd("ci_pass_rate", 95.0, 3, evidence=("run1", "run1", "run1")),
        _rd("ci_pass_rate", 95.0, 3, version="v0"),
    ],
)
def test_unbound_or_unprovable_readings_are_unknown(reading: KpiReading) -> None:
    assert _state(_snap({"ci_pass_rate": reading}), "ci_pass_rate") is KpiState.UNKNOWN


OWNER_DEF = KpiDefinition("nps", "v1", 40.0, "up", "pts", 1, source="owner_reported")


def _owner_rd(**kw: object) -> KpiReading:
    base: dict[str, object] = {
        "source": "owner_reported",
        "as_of": "2027-01-02T08:00:00Z",
        "evidence": ("report-17",),
        "producer": "owner",
    }
    base.update(kw)
    return _rd("nps", 55.0, 1, **base)  # type: ignore[arg-type]


def test_owner_reported_kpi_with_receipt_in_window_is_judged() -> None:
    s = _snap({"nps": _owner_rd()}, defs=[OWNER_DEF])
    (row,) = s.kpis
    assert row.state is KpiState.MET and row.producer == "owner" and row.evidence == ("report-17",)


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"producer": ""}, "no_report_receipt"),
        ({"evidence": (), "producer": "owner"}, "evidence_mismatch"),
        ({"as_of": "2026-12-01T00:00:00Z"}, "as_of_outside_window"),
        ({"as_of": "2027-01-02T09:00:01Z"}, "as_of_outside_window"),
    ],
)
def test_owner_report_needs_producer_receipt_inside_window(
    kw: dict[str, object], reason: str
) -> None:
    (row,) = _snap({"nps": _owner_rd(**kw)}, defs=[OWNER_DEF]).kpis
    assert (row.state, row.reason) == (KpiState.UNKNOWN, reason)


@pytest.mark.parametrize(
    "floor",
    [
        FloorResult("crew_ready", 0, 0, 0, 2, "met"),
        FloorResult("crew_ready", 2, 0, 0, 2, "met"),  # ids missing
        FloorResult("crew_ready", 2, 0, 0, 2, "below_floor", ready_prs=("a", "b")),
        FloorResult("merged", 0, 0, 0, 2, "waived"),  # no reason
    ],
)
def test_contradictory_floor_is_unknown(floor: FloorResult) -> None:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=6,
        cutoff=_cut(window=6),
        floor=floor,
        definitions=[],
        readings={},
        items=[],
    )
    assert s.floor.verdict == "unknown"


def test_unverified_snapshot_is_not_authoritative() -> None:
    assert _snap().authoritative and not _snap(evidence="").authoritative


def test_ownership_history_is_in_the_record_and_digest() -> None:
    a = _snap(
        items=[
            SnapshotItem(
                "w3",
                "carried",
                "seat",
                "engineer@p#2",
                previous_seat="engineer@p#1",
                assignment_receipt="roster-r1",
            )
        ]
    )
    b = _snap(
        items=[
            SnapshotItem(
                "w3",
                "carried",
                "seat",
                "engineer@p#2",
                previous_seat="engineer@p#3",
                assignment_receipt="roster-r1",
            )
        ]
    )
    assert a.items[0].previous_seat == "engineer@p#1"
    assert a.snapshot_id != b.snapshot_id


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


def test_conflicting_snapshots_for_one_window_are_left_out() -> None:
    w5a = _snap(window=5)
    w5b = _snap(window=5, items=_items(blockers=("ci_failure",)))
    w6 = _snap(window=6)
    assert repeat_carriers("t", "p", [w5a, w5b, w6]) == []
    assert repeat_carriers("t", "p", [w6, w5b, w5a]) == []


def test_unverified_windows_do_not_count() -> None:
    hist = [_snap(window=5, evidence=""), _snap(window=6)]
    assert repeat_carriers("t", "p", hist) == []


# ---- r3 residuals ---------------------------------------------------------------------


def test_window_digest_is_canonical_across_delimiters() -> None:
    a = first_window("tenant|part", "project", T0, 1, "v1")
    b = first_window("tenant", "part|project", T0, 1, "v1")
    assert a.digest != b.digest
    forged = PlanAuthorization(b.key, a.digest, "r", 1)
    assert (
        decide_start(b, T0 + timedelta(minutes=1), authorization=forged).disposition
        is Disposition.PENDING
    )


def test_blank_plan_revision_answers_nothing() -> None:
    s = _snap(_reads(70.0))
    blank = ProposedPlan("", frozenset({"fix-flaky-suite"}), frozenset())
    assert missing_responses(s, blank, [_resp(s, plan_revision="")]) == ["ci_pass_rate"]


@pytest.mark.parametrize(
    "floor",
    [
        FloorResult("typo", 2, 2, 0, 2, "met", ready_prs=("a", "b"), merged_prs=("a", "b")),  # type: ignore[arg-type]
        FloorResult("crew_ready", 2, 2, 0, 2, "great", ready_prs=("a", "b"), merged_prs=("a", "b")),  # type: ignore[arg-type]
    ],
)
def test_floor_enums_are_closed(floor: FloorResult) -> None:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=6,
        cutoff=_cut(window=6),
        floor=floor,
        definitions=[],
        readings={},
        items=[],
    )
    assert s.floor.verdict == "unknown"


@pytest.mark.parametrize(
    "reading",
    [
        replace(_rd("ci_pass_rate", 95.0, 3), cutoff_receipt="ev-other"),
        _rd("ci_pass_rate", 95.0, 3, evidence=("", " ", "  ")),
        _rd("ci_pass_rate", 95.0, 3, source="owner_reported", as_of="2040-01-01T00:00:00Z"),
    ],
)
def test_reading_must_match_cutoff_and_have_real_samples(reading: KpiReading) -> None:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=6,
        cutoff=_cut(window=6),
        floor=FLOOR,
        definitions=DEFS,
        readings={"ci_pass_rate": reading},
        items=_items(),
    )
    assert _state(s, "ci_pass_rate") is KpiState.UNKNOWN


def test_verified_never_claimed_item_gets_an_inert_reference() -> None:
    out = references_at_close(
        "t", "p", 6, [OpenItem("r", "held", "engineer@p#1", False, "", claimed=False)]
    )
    (ref,) = out.refs
    assert ref.claim_id is None and out.conflicts == ()
    assert not may_handoff(ref, _proof(old_claim_id="", old_claim_work_id="held"))


def test_unknown_claim_state_is_a_conflict() -> None:
    out = references_at_close("t", "p", 6, [OpenItem("r", "w1", None, False, "", claimed=None)])
    assert out.refs == () and "claim state" in out.conflicts[0].reason


def test_seat_without_assignment_receipt_is_unknown_ownership() -> None:
    s = _snap(items=[SnapshotItem("w1", "carried", "seat", "engineer@p#9")])
    assert s.seats == () and dict(s.unowned) == {"unknown": 1}


# ---- r4: one frozen evidence contract (cutoff receipt + whole definition) ------------


def test_moved_cutoff_is_a_different_receipt_and_never_the_same_proof() -> None:
    later = _cut(cutoff_at=CUTOFF + timedelta(hours=1))
    assert later.receipt_id != CUT.receipt_id
    base = _snap()
    moved = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=6,
        cutoff=later,
        floor=FLOOR,
        definitions=DEFS,
        readings=_reads(),  # bound to the original receipt
        items=_items(),
    )
    assert moved.snapshot_id != base.snapshot_id
    assert {r.reason for r in moved.kpis} == {"reading_out_of_scope"}
    assert moved.cutoff.cutoff_at == CUTOFF + timedelta(hours=1)


@pytest.mark.parametrize("kw", [{"watermark": "wm-2"}, {"evidence": ("ev-1", "ev-2")}])
def test_watermark_and_evidence_are_in_the_receipt(kw: dict[str, object]) -> None:
    assert _cut(**kw).receipt_id != CUT.receipt_id  # type: ignore[arg-type]


def test_cutoff_evidence_is_canonical_and_scoped() -> None:
    assert _cut(evidence=("b", "a", "a")).evidence_ids == ("a", "b")
    assert _cut(evidence=("a",)).evidence_digest != _cut("other", evidence=("a",)).evidence_digest
    with pytest.raises(ValueError):
        _cut(evidence=("a", " "))


@pytest.mark.parametrize(
    "bounds",
    [
        (CUTOFF, CUTOFF, CUTOFF),  # empty window
        (CUTOFF - timedelta(days=7), CUTOFF, CUTOFF - timedelta(hours=1)),  # cutoff before end
        (
            datetime(2026, 12, 26, 9, 0),  # naive
            CUTOFF,
            CUTOFF,
        ),
    ],
)
def test_cutoff_bounds_are_validated(bounds: tuple[datetime, datetime, datetime]) -> None:
    with pytest.raises(ValueError):
        CutoffReceipt("t", "p", 6, *bounds, "wm")


def test_receipt_for_another_window_is_refused() -> None:
    with pytest.raises(ValueError):
        build_snapshot(
            tenant_id="t",
            project_id="p",
            window_index=7,
            cutoff=CUT,
            floor=FLOOR,
            definitions=DEFS,
            readings={},
            items=[],
        )


@pytest.mark.parametrize("kw", [{"watermark": ""}, {"evidence": ()}])
def test_incomplete_receipt_is_unverified(kw: dict[str, object]) -> None:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=6,
        cutoff=_cut(**kw),  # type: ignore[arg-type]
        floor=FLOOR,
        definitions=DEFS,
        readings={},
        items=[],
    )
    assert not s.verified and {r.state for r in s.kpis} == {KpiState.UNVERIFIED}


def test_owner_report_against_a_computed_definition_is_unknown() -> None:
    reads = _reads()
    reads["ci_pass_rate"] = _rd(
        "ci_pass_rate",
        100.0,
        3,
        source="owner_reported",
        as_of="2027-01-02T08:00:00Z",
        producer="owner",
    )
    row = next(r for r in _snap(reads).kpis if r.key == "ci_pass_rate")
    assert (row.state, row.reason) == (KpiState.UNKNOWN, "source_mismatch")


def test_reading_for_another_repo_scope_is_unknown() -> None:
    d = KpiDefinition("ci_pass_rate", "v1", 90.0, "up", "%", 3, scope="repo:a")
    r = replace(_rd("ci_pass_rate", 95.0, 3), scope="repo:b")
    (row,) = _snap({"ci_pass_rate": r}, defs=[d]).kpis
    assert (row.state, row.reason, row.scope) == (KpiState.UNKNOWN, "scope_mismatch", "repo:a")
    (ok,) = _snap({"ci_pass_rate": replace(r, scope="repo:a")}, defs=[d]).kpis
    assert ok.state is KpiState.MET


@pytest.mark.parametrize("kw", [{"source": "rolling"}, {"scope": "repo:"}, {"scope": "team"}])
def test_invalid_definition_source_or_scope_is_unknown(kw: dict[str, object]) -> None:
    d = replace(DEFS[0], **kw)  # type: ignore[arg-type]
    (row,) = _snap(defs=[d]).kpis
    assert row.state is KpiState.UNKNOWN and row.reason.startswith("bad_")


def test_changed_unit_or_minimum_under_one_version_changes_the_snapshot() -> None:
    changed = [replace(DEFS[0], unit="seconds", min_samples=2), *DEFS[1:]]
    a, b = _snap(), _snap(defs=changed)
    assert a.snapshot_id != b.snapshot_id
    ra = next(r for r in a.kpis if r.key == "ci_pass_rate")
    rb = next(r for r in b.kpis if r.key == "ci_pass_rate")
    assert ra.definition_digest != rb.definition_digest and rb.definition == changed[0]
    later = _snap(window=7, defs=changed)
    assert definition_conflicts("t", "p", [a, later]) == [("ci_pass_rate", "v1")]
    assert definition_conflicts("t", "p", [a, _snap(window=7)]) == []


def test_response_bound_to_an_old_definition_does_not_count() -> None:
    s = _snap(_reads(70.0), defs=[replace(DEFS[0], unit="seconds"), *DEFS[1:]])
    assert missing_responses(s, PLAN, [_resp(s)]) == ["ci_pass_rate"]  # DEFS[0] digest
    row = next(r for r in s.kpis if r.key == "ci_pass_rate")
    assert missing_responses(s, PLAN, [_resp(s, definition_digest=row.definition_digest)]) == []


def test_every_row_says_why_it_has_its_state() -> None:
    s = _snap(_reads(70.0))
    assert {r.key: r.reason for r in s.kpis} == {
        "ci_duration": "met",
        "ci_pass_rate": "missed",
        "rework_rate": "met",
    }


# ---- r5: the reading side of the contract, floor ids, conflict record, item states ----


def test_reading_for_an_older_definition_under_the_same_version_is_unknown() -> None:
    changed = [replace(DEFS[0], unit="seconds", min_samples=2), *DEFS[1:]]
    stale = replace(_rd("ci_pass_rate", 95.0, 3), definition_digest=DEFS[0].digest)
    row = next(
        r for r in _snap({"ci_pass_rate": stale}, defs=changed).kpis if r.key == "ci_pass_rate"
    )
    assert (row.state, row.reason) == (KpiState.UNKNOWN, "definition_mismatch")
    fresh = replace(stale, definition_digest=changed[0].digest)
    row = next(
        r for r in _snap({"ci_pass_rate": fresh}, defs=changed).kpis if r.key == "ci_pass_rate"
    )
    assert row.state is KpiState.MET


@pytest.mark.parametrize(
    "floor",
    [
        FloorResult(
            "crew_ready", 2, 2, 0, 2, "met", ready_prs=("", "r#2"), merged_prs=("r#1", "r#2")
        ),
        FloorResult("merged", 2, 2, 0, 2, "met", ready_prs=("r#1", "r#2"), merged_prs=(" ", "r#2")),
        FloorResult(
            "crew_ready", 2, 2, 0, 2, "met", ready_prs=("r#1", "r#1 "), merged_prs=("a", "b")
        ),
    ],
)
def test_blank_or_duplicate_floor_ids_are_unknown(floor: FloorResult) -> None:
    s = build_snapshot(
        tenant_id="t",
        project_id="p",
        window_index=6,
        cutoff=CUT,
        floor=floor,
        definitions=[],
        readings={},
        items=[],
    )
    assert s.floor.verdict == "unknown"


def test_conflict_row_keeps_every_candidate_and_distinct_conflicts_differ() -> None:
    pct = KpiDefinition("ci_duration", "v1", 10.0, "down", "%", 3)
    sec = replace(pct, unit="seconds")
    day = replace(pct, unit="days")
    a = _snap(defs=[pct, sec])
    b = _snap(defs=[pct, day])
    (ra,) = a.kpis
    (rb,) = b.kpis
    assert ra.reason == "definition_conflict" and ra.candidates == tuple(
        sorted({pct.digest, sec.digest})
    )
    assert ra.definition_digest != rb.definition_digest and a.snapshot_id != b.snapshot_id
    # the conflict still gets a typed answer bound to exactly this conflict
    plan = ProposedPlan("plan-r2", frozenset(), frozenset({"restore-ci"}))
    ok = KpiResponse(
        "t", "p", 6, a.snapshot_id, "plan-r2", "ci_duration", ra.definition_digest,
        ResponseKind.EVIDENCE, "step:restore-ci",
    )  # fmt: skip
    assert "ci_duration" in needs_response(a)
    assert missing_responses(a, plan, [ok]) == []
    assert missing_responses(a, plan, [replace(ok, definition_digest=rb.definition_digest)]) == [
        "ci_duration"
    ]


@pytest.mark.parametrize(
    "item",
    [
        SnapshotItem("w1", "typo", "seat", "engineer@p#1", assignment_receipt="r"),  # type: ignore[arg-type]
        SnapshotItem("w1", "finished", "boss", "engineer@p#1", assignment_receipt="r"),  # type: ignore[arg-type]
    ],
)
def test_unknown_item_outcome_or_ownership_is_refused(item: SnapshotItem) -> None:
    with pytest.raises(ValueError):
        _snap(items=[item])
