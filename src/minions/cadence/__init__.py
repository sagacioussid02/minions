"""Sprint cadence core (openspec sprint-cadence-followups): pure records.

Logical windows with one terminal disposition, carry-over references and
the per-sprint KPI snapshot with its required responses. No I/O, no LLM,
no effects; nothing here is wired to the scheduler yet.
"""

from minions.cadence.carryover import CarryRef, CarryState, may_handoff, references_at_close
from minions.cadence.snapshot import (
    FloorResult,
    KpiResponse,
    KpiRow,
    KpiSnapshot,
    SeatRow,
    SnapshotItem,
    build_snapshot,
    missing_responses,
    needs_response,
)
from minions.cadence.windows import (
    Disposition,
    LogicalWindow,
    StartDecision,
    decide_start,
    next_window,
)

__all__ = [
    "CarryRef",
    "CarryState",
    "Disposition",
    "FloorResult",
    "KpiResponse",
    "KpiRow",
    "KpiSnapshot",
    "LogicalWindow",
    "SeatRow",
    "SnapshotItem",
    "StartDecision",
    "build_snapshot",
    "decide_start",
    "may_handoff",
    "missing_responses",
    "needs_response",
    "next_window",
    "references_at_close",
]
