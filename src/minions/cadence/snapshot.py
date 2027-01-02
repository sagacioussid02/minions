"""The per-sprint KPI snapshot and its responses (sprint-cadence-followups D4b).

At the terminal close one immutable snapshot holds the delivery floor as
the existing floor result, every leadership KPI frozen at the window's
start, carry-over counts (once per canonical work id) and per-seat rows
with ownership pinned at the cutoff. KPI values come from bounded
sprint-window readings: a caller never hands in a rolling percentage as a
sprint fact. Each KPI row has exactly one state. A snapshot without cutoff
evidence, or from a recovery close that could not reconstruct it, is
unverified: nothing in it is met.

The next plan answers every KPI that needs a response with a typed
response bound to this exact window, snapshot and definition version.
Per-seat rows record ownership and blockers; they never assign cause.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

ItemOutcome = Literal["finished", "carried", "dropped"]
Ownership = Literal["seat", "shared", "stand_in", "system", "unassigned", "unknown"]


class KpiState(StrEnum):
    MET = "met"
    MISSED = "missed"
    NO_TARGET = "no_target"
    INACTIVE = "inactive"
    INSUFFICIENT_SAMPLES = "insufficient_samples"
    UNKNOWN = "unknown"
    UNVERIFIED = "unverified"


NEEDS_RESPONSE = {
    KpiState.MISSED,
    KpiState.UNKNOWN,
    KpiState.UNVERIFIED,
    KpiState.INSUFFICIENT_SAMPLES,
}
EVIDENCE_OK = {KpiState.UNKNOWN, KpiState.UNVERIFIED, KpiState.INSUFFICIENT_SAMPLES}


@dataclass(frozen=True)
class KpiDefinition:
    """A definition as frozen at the window's start."""

    key: str
    version: str
    target: float | None
    direction: str  # "up" | "down"
    unit: str = ""
    min_samples: int = 1
    active: bool = True


@dataclass(frozen=True)
class KpiReading:
    """A bounded sprint-window reading, bound to its scope, window and
    definition version. ``value`` None = not read.

    ``source`` is ``window`` (computed over the window's bounded events,
    with one evidence id per sample) or ``owner_reported`` (with a UTC
    as-of time). Anything else, a rolling value included, is never judged.
    """

    tenant_id: str
    project_id: str
    window_index: int
    cutoff_evidence: str  # the cutoff evidence set the reading was taken against
    key: str
    definition_version: str
    value: float | None
    samples: int
    evidence: tuple[str, ...] = ()
    source: str = "window"
    as_of: str = ""


@dataclass(frozen=True)
class KpiRow:
    key: str
    definition_version: str
    state: KpiState
    value: float | None
    target: float | None
    direction: str
    samples: int
    evidence: tuple[str, ...]
    source: str
    as_of: str


@dataclass(frozen=True)
class FloorResult:
    """The existing floor result, stored whole."""

    basis: Literal["crew_ready", "merged"]
    crew_ready: int
    merged: int
    waiting_on_owner: int
    target: int
    verdict: Literal["met", "below_floor", "waived", "unknown"]
    waiver_reason: str = ""
    ready_prs: tuple[str, ...] = ()
    merged_prs: tuple[str, ...] = ()


@dataclass(frozen=True)
class SnapshotItem:
    work_id: str
    outcome: ItemOutcome
    ownership: Ownership
    seat: str | None = None  # the seat id for seat/shared/stand_in
    previous_seat: str | None = None
    blockers: tuple[str, ...] = ()  # owner_hold | ci_failure | permission | ...
    assignment_receipt: str = ""  # the assignment/roster revision pinned at cutoff
    review_outcomes: tuple[str, ...] = ()  # engineer-learning receipts, as recorded


@dataclass(frozen=True)
class SeatRow:
    seat: str
    ownership: Ownership
    owned: int
    finished: int
    carried: int
    dropped: int
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class KpiSnapshot:
    tenant_id: str
    project_id: str
    window_index: int
    cutoff_evidence: str
    verified: bool
    floor: FloorResult
    kpis: tuple[KpiRow, ...]
    planned: int
    finished: int
    carried: int
    dropped: int
    seats: tuple[SeatRow, ...]
    unowned: tuple[tuple[str, int], ...] = field(default=())  # (ownership, count)
    items: tuple[SnapshotItem, ...] = field(default=())  # full item records, in the digest
    snapshot_id: str = ""

    @property
    def authoritative(self) -> bool:
        """Only a verified snapshot's counts and rows may be served to
        planning or shown as facts; otherwise they are raw provenance."""
        return self.verified


def _utc_time(s: str) -> datetime | None:
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None and t.utcoffset() == timedelta(0) else None


def _finite(x: float | None) -> bool:
    return x is not None and math.isfinite(x)


def _row(d: KpiDefinition, r: KpiReading | None, verified: bool, cutoff_at: datetime) -> KpiRow:
    def mk(state: KpiState) -> KpiRow:
        return KpiRow(
            d.key,
            d.version,
            state,
            r.value if r else None,
            d.target,
            d.direction,
            r.samples if r else 0,
            r.evidence if r else (),
            r.source if r else "",
            r.as_of if r else "",
        )

    if not d.active:
        return mk(KpiState.INACTIVE)
    if not verified:
        return mk(KpiState.UNVERIFIED)
    if d.direction not in ("up", "down") or d.min_samples < 1:
        return mk(KpiState.UNKNOWN)
    if d.target is not None and not _finite(d.target):
        return mk(KpiState.UNKNOWN)
    if r is None or r.samples < 0 or r.definition_version != d.version:
        return mk(KpiState.UNKNOWN)
    if r.source == "window":
        ids = {e.strip() for e in r.evidence}
        if "" in ids or len(r.evidence) != r.samples or len(ids) != r.samples:
            return mk(KpiState.UNKNOWN)
    elif r.source == "owner_reported":
        at = _utc_time(r.as_of)
        if at is None or at > cutoff_at:
            return mk(KpiState.UNKNOWN)
    else:
        return mk(KpiState.UNKNOWN)
    if r.samples < d.min_samples:
        return mk(KpiState.INSUFFICIENT_SAMPLES)
    if not _finite(r.value):
        return mk(KpiState.UNKNOWN)
    if d.target is None:
        return mk(KpiState.NO_TARGET)
    assert r.value is not None
    met = r.value >= d.target if d.direction == "up" else r.value <= d.target
    return mk(KpiState.MET if met else KpiState.MISSED)


def _dedupe_items(items: Iterable[SnapshotItem]) -> list[SnapshotItem]:
    by: dict[str, SnapshotItem] = {}
    for it in items:
        if not it.work_id.strip():
            raise ValueError("a snapshot item needs its canonical work id")
        prev = by.get(it.work_id)
        if prev is None:
            by[it.work_id] = it
        elif prev != it:
            raise ValueError(f"conflicting records for work {it.work_id}")
    return [by[k] for k in sorted(by)]


def _digest(s: KpiSnapshot) -> str:
    blob = json.dumps(asdict(s), sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def build_snapshot(
    *,
    tenant_id: str,
    project_id: str,
    window_index: int,
    cutoff_evidence: str,
    floor: FloorResult,
    definitions: Sequence[KpiDefinition],
    readings: Mapping[str, KpiReading],
    items: Iterable[SnapshotItem],
    cutoff_at: datetime,
    reconstructed: bool = True,
) -> KpiSnapshot:
    """``reconstructed`` is False for a recovery close whose cutoff evidence
    could not be rebuilt; an empty ``cutoff_evidence`` is the same."""
    if not tenant_id.strip() or not project_id.strip() or window_index < 0:
        raise ValueError("a snapshot needs its tenant, project and window")
    if _utc_time(cutoff_at.isoformat()) is None:
        raise ValueError("cutoff_at must be UTC-aware")
    verified = reconstructed and bool(cutoff_evidence.strip())
    by_key: dict[str, list[KpiDefinition]] = defaultdict(list)
    for d in definitions:
        by_key[d.key].append(d)
    rows: list[KpiRow] = []
    for key in sorted(by_key):
        defs = set(by_key[key])
        reading = readings.get(key)
        if reading is not None and (
            reading.key,
            reading.tenant_id,
            reading.project_id,
            reading.window_index,
            reading.cutoff_evidence,
        ) != (key, tenant_id, project_id, window_index, cutoff_evidence):
            reading = None
        if len(defs) > 1:
            d0 = by_key[key][0]
            rows.append(
                KpiRow(key, "conflict", KpiState.UNKNOWN, None, None, d0.direction, 0, (), "", "")
            )
            continue
        rows.append(_row(next(iter(defs)), reading, verified, cutoff_at))
    its = _dedupe_items(items)
    per: dict[tuple[str, Ownership], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    blockers: dict[tuple[str, Ownership], set[str]] = defaultdict(set)
    unowned: dict[str, int] = defaultdict(int)
    for it in its:
        pinned = bool(it.assignment_receipt.strip())
        if (
            it.ownership in ("seat", "shared", "stand_in")
            and it.seat
            and it.seat.strip()
            and pinned
        ):
            k = (it.seat, it.ownership)
            per[k]["owned"] += 1
            per[k][it.outcome] += 1
            if it.outcome == "carried":
                blockers[k].update(it.blockers)
        else:
            unowned[it.ownership if it.ownership in ("system", "unassigned") else "unknown"] += 1
    seats = tuple(
        SeatRow(
            s,
            o,
            c["owned"],
            c["finished"],
            c["carried"],
            c["dropped"],
            tuple(sorted(blockers[(s, o)])),
        )
        for (s, o), c in sorted(per.items())
    )
    floor_out = floor if verified and _floor_consistent(floor) else _unverified_floor(floor)
    snap = KpiSnapshot(
        tenant_id=tenant_id,
        project_id=project_id,
        window_index=window_index,
        cutoff_evidence=cutoff_evidence,
        verified=verified,
        floor=floor_out,
        kpis=tuple(rows),
        planned=len(its),
        finished=sum(1 for i in its if i.outcome == "finished"),
        carried=sum(1 for i in its if i.outcome == "carried"),
        dropped=sum(1 for i in its if i.outcome == "dropped"),
        seats=seats,
        unowned=tuple(sorted(unowned.items())),
        items=tuple(its),
    )
    return replace(snap, snapshot_id=_digest(snap))


def _floor_consistent(f: FloorResult) -> bool:
    """Counts, ids, basis, target and verdict agree with each other."""
    if f.basis not in ("crew_ready", "merged") or f.verdict not in (
        "met",
        "below_floor",
        "waived",
        "unknown",
    ):
        return False
    if min(f.crew_ready, f.merged, f.waiting_on_owner, f.target) < 0:
        return False
    if len(set(f.ready_prs)) != f.crew_ready or len(set(f.merged_prs)) != f.merged:
        return False
    count = f.crew_ready if f.basis == "crew_ready" else f.merged
    if f.verdict == "met":
        return count >= f.target
    if f.verdict == "below_floor":
        return count < f.target
    if f.verdict == "waived":
        return count < f.target and bool(f.waiver_reason.strip())
    return True


def _unverified_floor(f: FloorResult) -> FloorResult:
    return FloorResult(
        f.basis if f.basis in ("crew_ready", "merged") else "crew_ready",
        f.crew_ready,
        f.merged,
        f.waiting_on_owner,
        f.target,
        "unknown",
        f.waiver_reason,
        f.ready_prs,
        f.merged_prs,
    )


def needs_response(s: KpiSnapshot) -> list[str]:
    """Keys the next plan must answer, the floor first when below or unknown."""
    keys = [r.key for r in s.kpis if r.state in NEEDS_RESPONSE]
    if s.floor.verdict in ("below_floor", "unknown"):
        keys.insert(0, "delivery_floor")
    return keys


class NoChangeReason(StrEnum):
    TARGET_UNDER_REVIEW = "target_under_review"
    OUTSIDE_CREW_CONTROL = "outside_crew_control"
    ALREADY_ADDRESSED = "already_addressed_by_open_item"


class ResponseKind(StrEnum):
    CHANGE = "change"
    EVIDENCE = "evidence"
    NO_CHANGE = "no_change"


@dataclass(frozen=True)
class ProposedPlan:
    """The immutable proposed plan revision the responses belong to."""

    revision: str
    item_ids: frozenset[str]
    process_steps: frozenset[str]


@dataclass(frozen=True)
class KpiResponse:
    tenant_id: str
    project_id: str
    window_index: int
    snapshot_id: str
    plan_revision: str
    key: str  # a KPI key or "delivery_floor"
    definition_version: str  # the KPI row's, or floor_scope() for the floor
    kind: ResponseKind
    target: str = ""  # "item:<plan item id>" or "step:<process step id>"
    reason: NoChangeReason | None = None


def floor_scope(s: KpiSnapshot) -> str:
    return f"floor:{s.floor.basis}:{s.floor.target}"


def _target_in_plan(target: str, plan: ProposedPlan) -> bool:
    kind, _, ident = target.partition(":")
    if kind == "item":
        return ident in plan.item_ids
    if kind == "step":
        return ident in plan.process_steps
    return False


def _valid(resp: KpiResponse, s: KpiSnapshot, plan: ProposedPlan, row: KpiRow | None) -> bool:
    if (
        resp.tenant_id,
        resp.project_id,
        resp.window_index,
        resp.snapshot_id,
        resp.plan_revision,
    ) != (s.tenant_id, s.project_id, s.window_index, s.snapshot_id, plan.revision):
        return False
    scope = row.definition_version if row is not None else floor_scope(s)
    if resp.definition_version != scope:
        return False
    if not isinstance(resp.kind, ResponseKind):
        return False
    if resp.reason is not None and not isinstance(resp.reason, NoChangeReason):
        return False
    if resp.kind is ResponseKind.CHANGE:
        return resp.reason is None and _target_in_plan(resp.target, plan)
    if resp.kind is ResponseKind.EVIDENCE:
        allowed = row.state in EVIDENCE_OK if row is not None else s.floor.verdict == "unknown"
        return allowed and resp.reason is None and _target_in_plan(resp.target, plan)
    return not resp.target and isinstance(resp.reason, NoChangeReason)


def missing_responses(
    s: KpiSnapshot, plan: ProposedPlan, responses: Iterable[KpiResponse]
) -> list[str]:
    """Keys still without a valid response bound to this snapshot and this
    plan revision; a plan with any is not offered."""
    if not plan.revision.strip():
        return needs_response(s)
    rows = {r.key: r for r in s.kpis}
    answered = {
        r.key
        for r in responses
        if (r.key == "delivery_floor" or r.key in rows)
        and _valid(r, s, plan, rows.get(r.key) if r.key != "delivery_floor" else None)
    }
    return [k for k in needs_response(s) if k not in answered]


@dataclass(frozen=True)
class RepeatCarry:
    seat: str
    windows: tuple[int, ...]
    blockers: tuple[str, ...]
    owner_held: bool  # every carry was blocked on the owner


def repeat_carriers(
    tenant_id: str, project_id: str, history: Iterable[KpiSnapshot], threshold: int = 2
) -> list[RepeatCarry]:
    """Seats (never the unassigned or unknown buckets) whose items carried
    in ``threshold`` or more distinct verified windows of this project.
    Owner-held carries are flagged as such; this names, never blames. A
    window with two different snapshots is left out until resolved."""
    by_window: dict[int, set[str]] = defaultdict(set)
    snaps: dict[int, KpiSnapshot] = {}
    for snap in history:
        if (snap.tenant_id, snap.project_id) != (tenant_id, project_id) or not snap.verified:
            continue
        by_window[snap.window_index].add(snap.snapshot_id)
        snaps[snap.window_index] = snap
    wins: dict[str, set[int]] = defaultdict(set)
    blk: dict[str, set[str]] = defaultdict(set)
    held: dict[str, list[bool]] = defaultdict(list)
    for window, ids in sorted(by_window.items()):
        if len(ids) != 1:
            continue  # conflicting snapshots for one window: no attribution until resolved
        snap = snaps[window]
        for row in snap.seats:
            if row.carried and row.ownership == "seat":
                wins[row.seat].add(snap.window_index)
                blk[row.seat].update(row.blockers)
                held[row.seat].append(row.blockers == ("owner_hold",))
    return [
        RepeatCarry(s, tuple(sorted(w)), tuple(sorted(blk[s])), all(held[s]))
        for s, w in sorted(wins.items())
        if len(w) >= threshold
    ]
