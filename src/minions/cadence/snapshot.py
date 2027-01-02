"""The per-sprint KPI snapshot and its responses (sprint-cadence-followups D4b).

At the terminal close one immutable snapshot holds the delivery floor, every
leadership KPI defined for the project, carry-over counts and per-seat rows.
An unreadable KPI is unknown, never zero or met. The next plan must carry a
response for every KPI that missed its target or is unknown.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

Good = Literal["up", "down"]
ItemOutcome = Literal["finished", "carried", "dropped"]


@dataclass(frozen=True)
class FloorResult:
    crew_ready: int
    merged: int
    waiting_on_owner: int
    target: int
    verdict: Literal["met", "below_floor", "waived", "unknown"]


@dataclass(frozen=True)
class KpiRow:
    key: str
    value: float | None  # None = unknown (not measured), never zero
    target: float | None
    good: Good

    @property
    def met(self) -> bool | None:
        """True/False against the target; None when unknown or no target."""
        if self.value is None or self.target is None:
            return None
        return self.value >= self.target if self.good == "up" else self.value <= self.target

    @property
    def unknown(self) -> bool:
        return self.value is None


@dataclass(frozen=True)
class SnapshotItem:
    work_id: str
    seat: str | None
    outcome: ItemOutcome


@dataclass(frozen=True)
class SeatRow:
    seat: str
    owned: int
    finished: int
    carried: int
    dropped: int


@dataclass(frozen=True)
class KpiSnapshot:
    tenant_id: str
    project_id: str
    window_index: int
    cutoff_evidence: str  # id of the pinned evidence set
    floor: FloorResult
    kpis: tuple[KpiRow, ...]
    planned: int
    finished: int
    carried: int
    dropped: int
    seats: tuple[SeatRow, ...]
    verified: bool = True  # False for a recovery close without cutoff evidence


def build_snapshot(
    *,
    tenant_id: str,
    project_id: str,
    window_index: int,
    cutoff_evidence: str,
    floor: FloorResult,
    kpi_defs: Iterable[tuple[str, float | None, Good]],
    kpi_values: Mapping[str, float | None],
    items: Iterable[SnapshotItem],
    verified: bool = True,
) -> KpiSnapshot:
    rows = tuple(KpiRow(key, kpi_values.get(key), target, good) for key, target, good in kpi_defs)
    its = list(items)
    per: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for it in its:
        seat = it.seat or "unassigned"
        per[seat]["owned"] += 1
        per[seat][it.outcome] += 1
    seats = tuple(
        SeatRow(s, c["owned"], c["finished"], c["carried"], c["dropped"])
        for s, c in sorted(per.items())
    )
    return KpiSnapshot(
        tenant_id=tenant_id,
        project_id=project_id,
        window_index=window_index,
        cutoff_evidence=cutoff_evidence,
        floor=floor,
        kpis=rows,
        planned=len(its),
        finished=sum(1 for i in its if i.outcome == "finished"),
        carried=sum(1 for i in its if i.outcome == "carried"),
        dropped=sum(1 for i in its if i.outcome == "dropped"),
        seats=seats,
        verified=verified,
    )


def needs_response(s: KpiSnapshot) -> list[str]:
    """KPI keys the next plan must answer: missed or unknown, plus the floor
    when it is below or unknown."""
    keys = [r.key for r in s.kpis if r.unknown or r.met is False]
    if s.floor.verdict in ("below_floor", "unknown"):
        keys.insert(0, "delivery_floor")
    return keys


@dataclass(frozen=True)
class KpiResponse:
    key: str
    change: str  # the item or process step, or "no change"
    reason: str = ""

    @property
    def valid(self) -> bool:
        if not self.change.strip():
            return False
        return self.change.strip().lower() != "no change" or bool(self.reason.strip())


def missing_responses(s: KpiSnapshot, responses: Iterable[KpiResponse]) -> list[str]:
    """Keys still without a valid response; a plan with any is not offered."""
    answered = {r.key for r in responses if r.valid}
    return [k for k in needs_response(s) if k not in answered]


def repeat_carriers(history: Iterable[KpiSnapshot], seat_threshold: int = 2) -> list[str]:
    """Seats whose items carried in ``seat_threshold`` or more of the given
    snapshots; the next plan's response must name them."""
    counts: dict[str, int] = defaultdict(int)
    for snap in history:
        for row in snap.seats:
            if row.carried:
                counts[row.seat] += 1
    return sorted(s for s, n in counts.items() if n >= seat_threshold)
