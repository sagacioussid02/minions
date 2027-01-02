"""Logical sprint windows (sprint-cadence-followups D1).

Window ``k`` of one tenant and project starts exactly at window ``k-1``'s
stored end and lasts the cadence version in force when it is created; its
interval is then immutable. Each window ends in exactly one terminal
disposition, started or missed, recorded once as an immutable receipt.
Until then it is boundary pending and may start whenever a plan bound to
this very window is authorized before its logical end; at its logical end
an unstartable window is finalized missed, with the real reason, and never
reopens.

This is a pure decision. It says what a start visit may record; it never
authorizes an effect by itself (the fenced claim and the plan revision do).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class Disposition(StrEnum):
    PENDING = "boundary_pending"
    STARTED = "started"
    MISSED = "missed"


class MissReason(StrEnum):
    """Why a window had no start by its end. Only recorded evidence picks
    one; nothing defaults to blaming the owner."""

    WAITING_ON_OWNER = "waiting_on_owner"  # a proposal sat unapproved
    NO_PLAN = "no_plan"  # no plan was drafted for the window
    EXPIRED_BEFORE_START = "expired_before_start"  # authorized, but no start visit in time
    OUTAGE = "outage"  # the scheduler or a dependency was down
    UNKNOWN = "unknown"


def _utc(t: datetime) -> bool:
    return t.tzinfo is not None and t.utcoffset() == timedelta(0)


@dataclass(frozen=True)
class WindowKey:
    tenant_id: str
    project_id: str
    index: int


@dataclass(frozen=True)
class LogicalWindow:
    tenant_id: str
    project_id: str
    index: int
    start: datetime
    end: datetime
    cadence_hours: int
    cadence_version: str

    def __post_init__(self) -> None:
        if not self.tenant_id.strip() or not self.project_id.strip():
            raise ValueError("a window needs its tenant and project")
        if self.index < 0:
            raise ValueError("a window index is never negative")
        if not self.cadence_version.strip():
            raise ValueError("a window needs its cadence version")
        if not (_utc(self.start) and _utc(self.end)):
            raise ValueError("window bounds must be UTC-aware")
        if self.cadence_hours <= 0 or self.end - self.start != timedelta(hours=self.cadence_hours):
            raise ValueError("a window's interval must equal its cadence")

    @property
    def key(self) -> WindowKey:
        return WindowKey(self.tenant_id, self.project_id, self.index)

    @property
    def digest(self) -> str:
        """Binds a record to this exact immutable definition (scope, index,
        UTC bounds, cadence and its version), not just to the key."""
        blob = json.dumps(
            [
                "window",
                self.tenant_id,
                self.project_id,
                self.index,
                self.start.isoformat(),
                self.end.isoformat(),
                self.cadence_hours,
                self.cadence_version,
            ],
            separators=(",", ":"),
        )
        return hashlib.sha256(blob.encode()).hexdigest()


def first_window(
    tenant_id: str, project_id: str, anchor: datetime, cadence_hours: int, cadence_version: str
) -> LogicalWindow:
    return LogicalWindow(
        tenant_id,
        project_id,
        0,
        anchor,
        anchor + timedelta(hours=cadence_hours),
        cadence_hours,
        cadence_version,
    )


def next_window(prev: LogicalWindow, cadence_hours: int, cadence_version: str) -> LogicalWindow:
    """Window ``prev.index + 1``, chained from ``prev``'s stored end, with
    the cadence in force now. ``prev`` is never changed."""
    return LogicalWindow(
        prev.tenant_id,
        prev.project_id,
        prev.index + 1,
        prev.end,
        prev.end + timedelta(hours=cadence_hours),
        cadence_hours,
        cadence_version,
    )


@dataclass(frozen=True)
class PlanAuthorization:
    """An approved plan revision bound to one window definition, under one
    fence. The store still compares fence and revision at write time."""

    window: WindowKey
    window_digest: str
    plan_revision: str
    fence_epoch: int

    def valid_for(self, window: LogicalWindow) -> bool:
        return (
            self.window == window.key
            and self.window_digest == window.digest
            and bool(self.plan_revision.strip())
            and self.fence_epoch >= 1
        )


@dataclass(frozen=True)
class WindowReceipt:
    """The window's one terminal disposition, written once and replayed
    as stored. A pending decision carries no receipt."""

    window: WindowKey
    window_digest: str
    disposition: Disposition
    scheduled_start: datetime
    actual_start: datetime | None
    plan_revision: str | None
    miss_reason: MissReason | None

    def consistent_with(self, w: LogicalWindow) -> bool:
        """A stored receipt is authority only if it is for this exact
        window definition and its fields agree with its disposition."""
        if (self.window, self.window_digest, self.scheduled_start) != (w.key, w.digest, w.start):
            return False
        if self.disposition is Disposition.STARTED:
            return (
                self.actual_start is not None
                and _utc(self.actual_start)
                and w.start <= self.actual_start < w.end
                and bool((self.plan_revision or "").strip())
                and self.miss_reason is None
            )
        if self.disposition is Disposition.MISSED:
            return (
                self.actual_start is None
                and self.plan_revision is None
                and self.miss_reason is not None
            )
        return False

    @property
    def delay(self) -> timedelta | None:
        if self.actual_start is None:
            return None
        return self.actual_start - self.scheduled_start


@dataclass(frozen=True)
class StartDecision:
    disposition: Disposition
    reason: str
    receipt: WindowReceipt | None  # set once terminal
    transitioned: bool  # True only on the visit that wrote the receipt


def decide_start(
    window: LogicalWindow,
    now: datetime,
    *,
    authorization: PlanAuthorization | None,
    prior: WindowReceipt | None = None,
    miss_reason: MissReason = MissReason.UNKNOWN,
) -> StartDecision:
    """What a start visit at ``now`` may record for ``window``.

    A stored receipt is replayed unchanged. Before the window starts nothing
    happens. Inside the window, an authorization bound to this window starts
    it with the real start time. At or after the logical end a still pending
    window is finalized missed: ``expired_before_start`` when a valid
    authorization existed, otherwise the evidenced ``miss_reason``.
    """
    if not _utc(now):
        raise ValueError("now must be UTC-aware")
    if prior is not None:
        if not prior.consistent_with(window):
            raise ValueError("stored receipt conflicts with this window definition")
        return StartDecision(prior.disposition, "already recorded", prior, transitioned=False)
    bound = authorization is not None and authorization.valid_for(window)
    if now < window.start:
        return StartDecision(Disposition.PENDING, "window not started", None, transitioned=False)
    if now >= window.end:
        reason = MissReason.EXPIRED_BEFORE_START if bound else miss_reason
        receipt = WindowReceipt(
            window.key, window.digest, Disposition.MISSED, window.start, None, None, reason
        )
        return StartDecision(Disposition.MISSED, reason.value, receipt, transitioned=True)
    if bound and authorization is not None:
        receipt = WindowReceipt(
            window.key,
            window.digest,
            Disposition.STARTED,
            window.start,
            now,
            authorization.plan_revision,
            None,
        )
        return StartDecision(Disposition.STARTED, "plan authorized", receipt, transitioned=True)
    wait = (
        "authorization not valid for this window"
        if authorization is not None
        else miss_reason.value
    )
    return StartDecision(Disposition.PENDING, wait, None, transitioned=False)
