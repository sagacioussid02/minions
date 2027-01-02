"""Logical sprint windows (sprint-cadence-followups D1).

Window ``k`` starts exactly at window ``k-1``'s stored end and lasts the
cadence version in force when it is created; its interval is then
immutable. Each window ends in exactly one terminal disposition, started or
missed. Until then it is boundary pending and may start whenever a plan is
authorized before its logical end; at its logical end an unstartable window
is finalized missed and never reopens.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class Disposition(StrEnum):
    PENDING = "boundary_pending"
    STARTED = "started"
    MISSED = "missed"


@dataclass(frozen=True)
class LogicalWindow:
    index: int
    start: datetime
    end: datetime
    cadence_hours: int
    cadence_version: str

    def __post_init__(self) -> None:
        if self.end <= self.start:
            raise ValueError("a window must end after it starts")


def first_window(anchor: datetime, cadence_hours: int, cadence_version: str) -> LogicalWindow:
    return LogicalWindow(
        0, anchor, anchor + timedelta(hours=cadence_hours), cadence_hours, cadence_version
    )


def next_window(prev: LogicalWindow, cadence_hours: int, cadence_version: str) -> LogicalWindow:
    """Window ``prev.index + 1``, chained from ``prev``'s stored end, with
    the cadence in force now. ``prev`` is never changed."""
    return LogicalWindow(
        prev.index + 1,
        prev.end,
        prev.end + timedelta(hours=cadence_hours),
        cadence_hours,
        cadence_version,
    )


@dataclass(frozen=True)
class StartDecision:
    disposition: Disposition
    reason: str
    scheduled_start: datetime
    actual_start: datetime | None = None

    @property
    def delay(self) -> timedelta | None:
        if self.actual_start is None:
            return None
        return self.actual_start - self.scheduled_start


def decide_start(
    window: LogicalWindow,
    now: datetime,
    *,
    plan_authorized: bool,
    current: Disposition = Disposition.PENDING,
    waiting_reason: str = "waiting_on_owner",
) -> StartDecision:
    """What a start visit at ``now`` may do for ``window``.

    A terminal disposition never changes. Before the window starts nothing
    happens. Inside the window, an authorized plan starts with the real
    start time recorded; otherwise the window stays pending with its reason.
    At or after the logical end, a still pending window is finalized missed
    and expired work never starts.
    """
    if current is not Disposition.PENDING:
        return StartDecision(current, "terminal disposition is final", window.start)
    if now < window.start:
        return StartDecision(Disposition.PENDING, "window not started", window.start)
    if now >= window.end:
        return StartDecision(Disposition.MISSED, waiting_reason, window.start)
    if plan_authorized:
        return StartDecision(Disposition.STARTED, "plan authorized", window.start, actual_start=now)
    return StartDecision(Disposition.PENDING, waiting_reason, window.start)
