"""The knowledge catch-up visit (company-knowledge K-2, task 2).

A refresh-only ``proposal_check`` visit (payload ``{"knowledge_refresh":
true}``) refreshes the tenant's enabled projects that are due, oldest-due
first: at most :data:`PER_VISIT` of them and :data:`VISIT_SECONDS` in total.

Due rule, from cheap reads only (one ``ls-remote``, the stored roster and
direction revisions, the receipts; never a clone):

* no current baseline;
* the remote default head differs from the current baseline's SHA;
* the roster hash or direction revision differs from the last success's;
* the last ``written`` or ``unchanged`` receipt is older than 24 hours;
* the last attempt failed and its backoff (1, 2, 4, 8, then 24 hours) passed.
  While a failed project backs off it is not due at all.

A due project that this visit has no room for gets a ``skipped/deferred``
receipt carrying its due time, so its delay is measured: a later attempt keeps
the earliest due time, and any receipt that starts more than one tick after it
is marked ``overdue``. Nothing here makes a model call or raises.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from minions.intelligence.model import RefreshReceipt
from minions.intelligence.refresh import (
    CATCH_UP_TICK,
    DEFAULT_DEADLINE_SECONDS,
    Fence,
    Fenced,
    RefreshResult,
    safe_message,
)
from minions.startup.identity import ProjectRef

PER_VISIT = 3
VISIT_SECONDS = 600.0
PROBE_SECONDS = 30.0
#: A refresh is not started with less time than this left in the visit.
MIN_REFRESH_SECONDS = 30.0
DAILY = timedelta(hours=24)
BACKOFF = (
    timedelta(hours=1),
    timedelta(hours=2),
    timedelta(hours=4),
    timedelta(hours=8),
    timedelta(hours=24),
)
SUCCESS = ("written", "unchanged")
DEFERRED = "deferred"


@dataclass(frozen=True)
class Probe:
    """The due rule's cheap reads; None means it could not be read."""

    head: str | None
    roster_hash: str | None
    direction_revision: str | None


@dataclass(frozen=True)
class Project:
    """One enabled project: its canonical identity and its manifest."""

    ref: ProjectRef
    manifest: Any = None
    repo: str = ""


@dataclass(frozen=True)
class Due:
    project: Project
    due_at: datetime
    reasons: tuple[str, ...]
    last_success: datetime | None
    overdue: bool


@dataclass
class VisitReport:
    probed: int = 0
    due: int = 0
    unprobed: int = 0
    backing_off: int = 0
    results: list[tuple[str, RefreshResult]] = field(default_factory=list)
    deferred: list[str] = field(default_factory=list)
    overdue: int = 0
    problems: list[str] = field(default_factory=list)

    def summary(self) -> str:
        counts: dict[str, int] = {}
        for _project, r in self.results:
            counts[r.outcome] = counts.get(r.outcome, 0) + 1
        done = ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"
        line = (
            f"knowledge refresh: {self.due} due of {self.probed} probed; refreshed: {done}; "
            f"deferred {len(self.deferred)}; overdue {self.overdue}"
        )
        if self.backing_off:
            line += f"; backing off {self.backing_off}"
        if self.unprobed:
            line += f"; not probed (no time left) {self.unprobed}"
        if self.problems:
            line += "; " + "; ".join(self.problems[:3])
        return line


def _finished(r: RefreshReceipt) -> datetime:
    return r.finished_at or r.started_at


def backoff_after(failures: int) -> timedelta:
    """The wait after ``failures`` consecutive failed attempts (>= 1)."""
    return BACKOFF[min(max(failures, 1), len(BACKOFF)) - 1]


def due_state(
    project: Project,
    receipts: Sequence[RefreshReceipt],
    current_sha: str | None,
    has_current: bool,
    probe: Probe,
    now: datetime,
) -> Due | None:
    """Whether the project is due now, with why and since when; None when
    it is not due (including while a failed project backs off)."""
    ordered = sorted(receipts, key=lambda r: (r.started_at, r.epoch))
    final = [r for r in ordered if r.outcome != "in_flight"]
    successes = [r for r in final if r.outcome in SUCCESS]
    last_success = successes[-1] if successes else None
    after_success = [r for r in final if last_success is None or r.epoch > last_success.epoch]
    failures = [r for r in after_success if r.outcome == "failed"]
    attempts = [r for r in after_success if r.reason_code != DEFERRED]
    last_attempt = attempts[-1] if attempts else None

    natural: list[tuple[str, datetime]] = []
    if last_attempt is not None and last_attempt.outcome == "failed":
        until = _finished(last_attempt) + backoff_after(len(failures))
        if now < until:
            return None  # backing off: never holds the front of the queue
        natural.append(("retry", until))
    if not has_current:
        natural.append(("no_baseline", now))
    else:
        if probe.head is None:
            natural.append(("head_unknown", now))
        elif probe.head != current_sha:
            natural.append(("head_moved", now))
        if last_success is not None:
            if probe.roster_hash != last_success.roster_hash:
                natural.append(("roster_changed", now))
            if probe.direction_revision != last_success.direction_revision:
                natural.append(("direction_changed", now))
    if last_success is None:
        if has_current and not natural:
            natural.append(("no_success_receipt", now))
    elif _finished(last_success) + DAILY <= now:
        natural.append(("daily", _finished(last_success) + DAILY))
    if not natural:
        return None
    # A deferral since the last real attempt carries its (earlier) due time.
    since = last_attempt.epoch if last_attempt is not None else 0
    carried = [
        r.due_at
        for r in after_success
        if r.reason_code == DEFERRED and r.epoch > since and r.due_at is not None
    ]
    due_at = min([t for _, t in natural] + carried)
    return Due(
        project=project,
        due_at=due_at,
        reasons=tuple(code for code, _ in natural),
        last_success=_finished(last_success) if last_success is not None else None,
        overdue=now - due_at > CATCH_UP_TICK,
    )


def oldest_due_first(dues: Sequence[Due]) -> list[Due]:
    """Never refreshed first, then the oldest last success."""
    floor = datetime.min.replace(tzinfo=UTC)
    return sorted(
        dues,
        key=lambda d: (
            d.last_success is not None,
            d.last_success or floor,
            d.due_at,
            d.project.ref.project_id,
        ),
    )


def _defer(store: Any, due: Due, now: datetime) -> bool:
    """Record that a due project waited (its due time and overdue flag)."""
    ref = due.project.ref
    claim = store.claim_refresh(
        tenant_id=ref.tenant_id, project_id=ref.project_id, generation=ref.generation,
        reason="catch_up", lease_seconds=60, now=now, due_at=due.due_at, overdue=due.overdue,
    )  # fmt: skip
    if claim is None:
        return False  # another refresh holds it: that attempt is the record
    recorded = store.finish_refresh(
        claim, outcome="skipped", reason_code=DEFERRED, finished_at=now,
        message="due, but this visit had no room for it",
    )  # fmt: skip
    return bool(recorded == "skipped")


def run_visit(
    projects: Sequence[Project],
    *,
    store: Any,
    probe_for: Callable[[Project, Fence], Probe],
    refresh_for: Callable[[Project, Due, float], RefreshResult],
    now: Callable[[], datetime] = lambda: datetime.now(tz=UTC),
    per_visit: int = PER_VISIT,
    visit_seconds: float = VISIT_SECONDS,
) -> VisitReport:
    """One catch-up visit over one tenant's enabled projects. Never raises."""
    report = VisitReport()
    start = now()
    deadline = start + timedelta(seconds=visit_seconds)
    dues: list[Due] = []
    for i, p in enumerate(projects):
        if (deadline - now()).total_seconds() < MIN_REFRESH_SECONDS:
            report.unprobed = len(projects) - i
            break
        fence = Fence(
            deadline=min(deadline, now() + timedelta(seconds=PROBE_SECONDS)),
            now=now,
            holds=lambda: True,
        )
        try:
            probe = probe_for(p, fence)
        except Fenced:
            probe = Probe(None, None, None)
        except Exception as e:  # noqa: BLE001 - an unreadable probe is unknown
            report.problems.append(safe_message(f"probe: {type(e).__name__}: {e}"))
            probe = Probe(None, None, None)
        report.probed += 1
        ref = p.ref
        try:
            receipts = store.refresh_receipts(ref.tenant_id, ref.project_id, ref.generation)
            current = store.current(ref.tenant_id, ref.project_id, ref.generation)
        except Exception as e:  # noqa: BLE001 - an unreadable store is reported
            report.problems.append(safe_message(f"store: {type(e).__name__}: {e}"))
            continue
        sha = getattr(current, "repo_sha", None) if current is not None else None
        due = due_state(p, receipts, sha, current is not None, probe, now())
        if due is None:
            if _backing_off(receipts, now()):
                report.backing_off += 1
            continue
        dues.append(due)
    report.due = len(dues)
    queue = oldest_due_first(dues)
    taken = 0
    for due in queue:
        left = (deadline - now()).total_seconds()
        if taken >= per_visit or left < MIN_REFRESH_SECONDS:
            try:
                if _defer(store, due, now()):
                    report.deferred.append(due.project.ref.project_id)
                    report.overdue += int(due.overdue)
            except Exception as e:  # noqa: BLE001 - reported, never raised
                report.problems.append(safe_message(f"defer: {type(e).__name__}: {e}"))
            continue
        taken += 1
        try:
            result = refresh_for(due.project, due, min(float(DEFAULT_DEADLINE_SECONDS), left))
        except Exception as e:  # noqa: BLE001 - one project's failure is its own
            result = RefreshResult("failed", "internal", safe_message(f"{type(e).__name__}: {e}"))
        report.results.append((due.project.ref.project_id, result))
        report.overdue += int(due.overdue)
    return report


def _backing_off(receipts: Sequence[RefreshReceipt], now: datetime) -> bool:
    final = [r for r in receipts if r.outcome != "in_flight" and r.reason_code != DEFERRED]
    if not final:
        return False
    last = max(final, key=lambda r: (r.started_at, r.epoch))
    return last.outcome == "failed"


__all__ = [
    "BACKOFF",
    "DAILY",
    "PER_VISIT",
    "VISIT_SECONDS",
    "Due",
    "Probe",
    "Project",
    "VisitReport",
    "backoff_after",
    "due_state",
    "oldest_due_first",
    "run_visit",
]
