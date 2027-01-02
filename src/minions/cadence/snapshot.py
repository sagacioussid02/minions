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
ITEM_OUTCOMES: frozenset[str] = frozenset({"finished", "carried", "dropped"})
OWNERSHIPS: frozenset[str] = frozenset(
    {"seat", "shared", "stand_in", "system", "unassigned", "unknown"}
)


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


KpiSource = Literal["computed", "owner_reported"]
KPI_SOURCES: frozenset[str] = frozenset({"computed", "owner_reported"})


def _canon(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, default=str, separators=(",", ":"))


def _sha(obj: object) -> str:
    return hashlib.sha256(_canon(obj).encode()).hexdigest()[:32]


def _utc_time(s: str) -> datetime | None:
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None and t.utcoffset() == timedelta(0) else None


def _is_utc(t: datetime) -> bool:
    return t.tzinfo is not None and t.utcoffset() == timedelta(0)


def _valid_scope(scope: str) -> bool:
    if scope == "project":
        return True
    kind, _, repo = scope.partition(":")
    return kind == "repo" and bool(repo.strip()) and repo == repo.strip()


@dataclass(frozen=True)
class CutoffReceipt:
    """The bound cutoff a snapshot and its readings are taken against.

    It holds the window's logical bounds, the cutoff time, the event
    watermark read up to, and the canonical evidence ids, all scoped to one
    tenant, project and window. ``receipt_id`` covers every field, so a
    moved cutoff, a different watermark or different evidence is a
    different receipt, never the same proof.
    """

    tenant_id: str
    project_id: str
    window_index: int
    window_start: datetime
    window_end: datetime
    cutoff_at: datetime
    watermark: str
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.tenant_id.strip() or not self.project_id.strip() or self.window_index < 0:
            raise ValueError("a cutoff receipt needs its tenant, project and window")
        if not all(_is_utc(t) for t in (self.window_start, self.window_end, self.cutoff_at)):
            raise ValueError("window bounds and cutoff must be UTC-aware")
        if not self.window_start < self.window_end <= self.cutoff_at:
            raise ValueError("need window_start < window_end <= cutoff_at")
        ids = [e.strip() for e in self.evidence_ids]
        if any(not e for e in ids):
            raise ValueError("cutoff evidence ids must be non-blank")
        object.__setattr__(self, "evidence_ids", tuple(sorted(set(ids))))
        object.__setattr__(self, "watermark", self.watermark.strip())

    @property
    def evidence_digest(self) -> str:
        return _sha([self.tenant_id, self.project_id, self.window_index, self.evidence_ids])

    @property
    def complete(self) -> bool:
        """A watermark and at least one evidence id were recorded."""
        return bool(self.watermark) and bool(self.evidence_ids)

    @property
    def receipt_id(self) -> str:
        return _sha(
            {
                "tenant": self.tenant_id,
                "project": self.project_id,
                "window": self.window_index,
                "start": self.window_start.isoformat(),
                "end": self.window_end.isoformat(),
                "cutoff": self.cutoff_at.isoformat(),
                "watermark": self.watermark,
                "evidence": self.evidence_digest,
            }
        )


@dataclass(frozen=True)
class KpiDefinition:
    """A definition as frozen at the window's start. Every field is part
    of the definition's digest: the same key and version with a different
    unit, minimum, source, scope, direction, target or active flag is a
    different definition, never hidden behind the version string.

    ``source`` says how the KPI is produced (``computed`` from bounded
    window events, or ``owner_reported``); ``scope`` is ``project`` or
    ``repo:<repo id>``. A reading must match both.
    """

    key: str
    version: str
    target: float | None
    direction: str  # "up" | "down"
    unit: str = ""
    min_samples: int = 1
    active: bool = True
    source: str = "computed"
    scope: str = "project"

    @property
    def digest(self) -> str:
        return _sha(asdict(self))


@dataclass(frozen=True)
class KpiReading:
    """A bounded sprint-window reading, bound to its scope, window, cutoff
    receipt and definition version. ``value`` None = not read.

    ``evidence`` holds one non-blank id per sample: the bounded window
    events for a ``computed`` reading, the report receipt(s) for an
    ``owner_reported`` one, which also names its ``producer`` and a UTC
    ``as_of`` inside the window. A rolling value is never judged.
    """

    tenant_id: str
    project_id: str
    window_index: int
    cutoff_receipt: str  # CutoffReceipt.receipt_id the reading was taken against
    key: str
    definition_version: str
    value: float | None
    samples: int
    evidence: tuple[str, ...] = ()
    source: str = "computed"
    as_of: str = ""
    scope: str = "project"
    producer: str = ""
    definition_digest: str = ""  # KpiDefinition.digest it was produced for


@dataclass(frozen=True)
class KpiRow:
    """One KPI's judged row, carrying the whole frozen definition (None
    only for a conflict), its digest and the reading's provenance, with
    ``reason`` saying why the row has its state. A conflict row keeps the
    digests of every candidate definition in ``candidates``."""

    key: str
    definition_version: str
    definition_digest: str
    definition: KpiDefinition | None
    state: KpiState
    reason: str
    scope: str
    value: float | None
    target: float | None
    direction: str
    samples: int
    evidence: tuple[str, ...]
    source: str
    producer: str
    as_of: str
    candidates: tuple[str, ...] = ()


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
    cutoff: CutoffReceipt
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
    def cutoff_receipt(self) -> str:
        return self.cutoff.receipt_id

    @property
    def authoritative(self) -> bool:
        """Only a verified snapshot's counts and rows may be served to
        planning or shown as facts; otherwise they are raw provenance."""
        return self.verified


def _finite(x: float | None) -> bool:
    return x is not None and math.isfinite(x)


def _definition_problem(d: KpiDefinition) -> str:
    if d.direction not in ("up", "down"):
        return "bad_direction"
    if d.min_samples < 1:
        return "bad_min_samples"
    if d.target is not None and not _finite(d.target):
        return "bad_target"
    if d.source not in KPI_SOURCES:
        return "bad_source"
    if not _valid_scope(d.scope):
        return "bad_scope"
    return ""


def _reading_problem(d: KpiDefinition, r: KpiReading, cutoff: CutoffReceipt) -> str:
    if r.definition_version != d.version:
        return "version_mismatch"
    if r.definition_digest != d.digest:
        return "definition_mismatch"
    if r.source != d.source:
        return "source_mismatch"
    if r.scope != d.scope:
        return "scope_mismatch"
    if r.samples < 0:
        return "bad_samples"
    ids = {e.strip() for e in r.evidence}
    if "" in ids or len(r.evidence) != r.samples or len(ids) != r.samples:
        return "evidence_mismatch"
    if r.source == "owner_reported":
        at = _utc_time(r.as_of)
        if at is None:
            return "as_of_unreadable"
        if not cutoff.window_start <= at <= cutoff.cutoff_at:
            return "as_of_outside_window"
        if not r.producer.strip() or r.samples < 1:
            return "no_report_receipt"
    return ""


def _row(
    d: KpiDefinition, r: KpiReading | None, verified: bool, cutoff: CutoffReceipt, why: str = ""
) -> KpiRow:
    def mk(state: KpiState, reason: str) -> KpiRow:
        return KpiRow(
            key=d.key,
            definition_version=d.version,
            definition_digest=d.digest,
            definition=d,
            state=state,
            reason=reason,
            scope=d.scope,
            value=r.value if r else None,
            target=d.target,
            direction=d.direction,
            samples=r.samples if r else 0,
            evidence=r.evidence if r else (),
            source=r.source if r else "",
            producer=r.producer if r else "",
            as_of=r.as_of if r else "",
        )

    if not d.active:
        return mk(KpiState.INACTIVE, "inactive")
    if not verified:
        return mk(KpiState.UNVERIFIED, "cutoff_unverified")
    problem = _definition_problem(d)
    if problem:
        return mk(KpiState.UNKNOWN, problem)
    if r is None:
        return mk(KpiState.UNKNOWN, why or "no_reading")
    problem = _reading_problem(d, r, cutoff)
    if problem:
        return mk(KpiState.UNKNOWN, problem)
    if r.samples < d.min_samples:
        return mk(KpiState.INSUFFICIENT_SAMPLES, "below_min_samples")
    if not _finite(r.value):
        return mk(KpiState.UNKNOWN, "value_not_finite")
    if d.target is None:
        return mk(KpiState.NO_TARGET, "no_target")
    assert r.value is not None
    met = r.value >= d.target if d.direction == "up" else r.value <= d.target
    return mk(KpiState.MET, "met") if met else mk(KpiState.MISSED, "missed")


def _conflict_row(key: str, defs: Iterable[KpiDefinition]) -> KpiRow:
    candidates = tuple(sorted({d.digest for d in defs}))
    return KpiRow(
        key=key,
        definition_version="conflict",
        definition_digest="conflict:" + _sha(candidates),
        definition=None,
        state=KpiState.UNKNOWN,
        reason="definition_conflict",
        scope="",
        value=None,
        target=None,
        direction="",
        samples=0,
        evidence=(),
        source="",
        producer="",
        as_of="",
        candidates=candidates,
    )


def _dedupe_items(items: Iterable[SnapshotItem]) -> list[SnapshotItem]:
    by: dict[str, SnapshotItem] = {}
    for it in items:
        if not it.work_id.strip():
            raise ValueError("a snapshot item needs its canonical work id")
        if it.outcome not in ITEM_OUTCOMES or it.ownership not in OWNERSHIPS:
            raise ValueError(f"work {it.work_id} has an unknown outcome or ownership")
        prev = by.get(it.work_id)
        if prev is None:
            by[it.work_id] = it
        elif prev != it:
            raise ValueError(f"conflicting records for work {it.work_id}")
    return [by[k] for k in sorted(by)]


def _digest(s: KpiSnapshot) -> str:
    body = asdict(s)
    body["cutoff"] = {
        "receipt_id": s.cutoff.receipt_id,
        "evidence_digest": s.cutoff.evidence_digest,
        **body["cutoff"],
    }
    return _sha(body)


def build_snapshot(
    *,
    tenant_id: str,
    project_id: str,
    window_index: int,
    cutoff: CutoffReceipt,
    floor: FloorResult,
    definitions: Sequence[KpiDefinition],
    readings: Mapping[str, KpiReading],
    items: Iterable[SnapshotItem],
    reconstructed: bool = True,
) -> KpiSnapshot:
    """``reconstructed`` is False for a recovery close whose cutoff could
    not be rebuilt; a cutoff receipt with no watermark or no evidence is
    the same. A receipt for another tenant, project or window is refused.
    """
    if not tenant_id.strip() or not project_id.strip() or window_index < 0:
        raise ValueError("a snapshot needs its tenant, project and window")
    if (cutoff.tenant_id, cutoff.project_id, cutoff.window_index) != (
        tenant_id,
        project_id,
        window_index,
    ):
        raise ValueError("the cutoff receipt belongs to another tenant, project or window")
    verified = reconstructed and cutoff.complete
    bound = (tenant_id, project_id, window_index, cutoff.receipt_id)
    by_key: dict[str, list[KpiDefinition]] = defaultdict(list)
    for d in definitions:
        by_key[d.key].append(d)
    rows: list[KpiRow] = []
    for key in sorted(by_key):
        defs = set(by_key[key])
        if len(defs) > 1:
            rows.append(_conflict_row(key, defs))
            continue
        reading = readings.get(key)
        why = ""
        if reading is not None and (
            reading.key,
            (reading.tenant_id, reading.project_id, reading.window_index, reading.cutoff_receipt),
        ) != (key, bound):
            reading, why = None, "reading_out_of_scope"
        rows.append(_row(next(iter(defs)), reading, verified, cutoff, why))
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
        cutoff=cutoff,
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
    for ids, count in ((f.ready_prs, f.crew_ready), (f.merged_prs, f.merged)):
        clean = {i.strip() for i in ids}
        if "" in clean or len(ids) != count or len(clean) != count:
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
    definition_digest: str  # the KPI row's definition digest, or floor_scope() for the floor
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
    scope = row.definition_digest if row is not None else floor_scope(s)
    if resp.definition_digest != scope:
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


def definition_conflicts(
    tenant_id: str, project_id: str, history: Iterable[KpiSnapshot]
) -> list[tuple[str, str]]:
    """(key, version) pairs that froze to two different definitions across
    this project's snapshots: the same version string hiding a changed
    unit, minimum, source, scope or target. Such a KPI is not compared
    across windows until the definition is re-versioned."""
    seen: dict[tuple[str, str], set[str]] = defaultdict(set)
    for snap in history:
        if (snap.tenant_id, snap.project_id) != (tenant_id, project_id):
            continue
        for row in snap.kpis:
            if row.definition is not None:
                seen[(row.key, row.definition_version)].add(row.definition_digest)
    return sorted(k for k, digests in seen.items() if len(digests) > 1)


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
