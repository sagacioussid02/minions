"""The knowledge catch-up visit (company-knowledge K-2, task 2).

A refresh-only ``proposal_check`` visit (payload ``{"knowledge_refresh":
true}``) refreshes the tenant's enabled projects that are due: at most
:data:`PER_VISIT` of them, inside one :data:`VISIT_SECONDS` deadline that
covers discovery, reads, probes, deferrals and refreshes.

A visit works in this order, and re-checks the cohort and switch before
every probe, deferral and refresh (a project turned off mid-visit gets no
further read or receipt):

1. **Local state** (no network): the current pointer, its exact baseline
   (scope and SHA checked), the success receipt that made or confirmed that
   baseline, failures since it, and the earliest unresolved due time.
2. **Local due rule**: no baseline; a current that cannot be verified; no
   success receipt for the current baseline; that success is 24 hours old;
   or a failure's backoff (1, 2, 4, 8, then 24 hours) has passed. While a
   project backs off it is not probed, refreshed or deferred.
3. **Probes** (one ``ls-remote`` and the roster and direction revisions; no
   clone) only for projects not already due, at most :data:`MAX_PROBES` and
   a third of the visit, starting at an offset that rotates every tick, so a
   large cohort is observed across ticks and refresh time stays reserved.
4. **Deferrals first, then refreshes**: due projects past the per-visit cap
   get a ``skipped/deferred`` receipt with their owed due time; then the
   oldest-due (never refreshed first, then the oldest success) are refreshed
   with the visit's absolute deadline.

A project's owed due time is the earliest ``due_at`` on any receipt since its
last success, so failures and deferrals never reset how late it is, and a
receipt that starts more than one tick after it is marked ``overdue``.
Nothing here makes a model call or raises.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from minions.intelligence.model import RefreshReceipt
from minions.intelligence.refresh import (
    CATCH_UP_TICK,
    Fence,
    Fenced,
    RefreshResult,
    safe_message,
)
from minions.startup.identity import ProjectRef

PER_VISIT = 3
VISIT_SECONDS = 600.0
PROBE_SECONDS = 30.0
MAX_PROBES = 12
#: Probes may use at most this share of the visit; the rest is for refreshes.
PROBE_SHARE = 1 / 3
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
#: Skips that are attempts which failed to reach the source, so they back off.
RETRIABLE_SKIPS = frozenset({"no_access", "no_identity"})
BackingOff = Literal["backing_off"]
BACKING_OFF: BackingOff = "backing_off"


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
class Local:
    """A project's state from the store alone (no network)."""

    project: Project
    has_current: bool
    current_sha: str | None
    verified: bool
    success: RefreshReceipt | None
    failures: int
    retry_at: datetime | None
    owed: datetime | None


@dataclass(frozen=True)
class Due:
    project: Project
    due_at: datetime
    reasons: tuple[str, ...]
    last_success: datetime | None
    overdue: bool
    failures: int = 0


@dataclass
class VisitReport:
    read: int = 0
    unread: int = 0
    disabled: int = 0
    probed: int = 0
    unprobed: int = 0
    due: int = 0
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
            f"knowledge refresh: {self.due} due of {self.read} read, {self.probed} probed; "
            f"refreshed: {done}; deferred {len(self.deferred)}; overdue {self.overdue}"
        )
        for label, n in (
            ("backing off", self.backing_off),
            ("turned off", self.disabled),
            ("not probed this visit", self.unprobed),
            ("not read (no time left)", self.unread),
        ):
            if n:
                line += f"; {label} {n}"
        if self.problems:
            line += "; " + "; ".join(self.problems[:3])
        return line


def _finished(r: RefreshReceipt) -> datetime:
    return r.finished_at or r.started_at


def backoff_after(failures: int) -> timedelta:
    """The wait after ``failures`` consecutive failed attempts (>= 1)."""
    return BACKOFF[min(max(failures, 1), len(BACKOFF)) - 1]


def _is_failure(r: RefreshReceipt) -> bool:
    return r.outcome == "failed" or (r.outcome == "skipped" and r.reason_code in RETRIABLE_SKIPS)


def _skip_only(r: RefreshReceipt) -> bool:
    """A legitimate skip (turned off, enrolled, in flight, deferred) or a
    superseded attempt: not a failure, and not a success either."""
    return r.outcome in ("skipped", "superseded") and not _is_failure(r)


def local_state(project: Project, store: Any) -> Local:
    """Read a project's state from the store: the current pointer, the exact
    baseline it names, the success that made or confirmed it, and what is
    owed since. A current that does not check out is reported unverified."""
    ref = project.ref
    receipts = sorted(
        store.refresh_receipts(ref.tenant_id, ref.project_id, ref.generation),
        key=lambda r: (r.epoch, r.started_at),
    )
    current = store.current(ref.tenant_id, ref.project_id, ref.generation)
    sha: str | None = None
    verified = False
    success: RefreshReceipt | None = None
    if current is not None:
        found = store.get_version(current.baseline_id)
        baseline = found[0] if found else None
        if (
            baseline is not None
            and baseline.id == current.baseline_id
            and (baseline.tenant_id, baseline.project_id, baseline.generation)
            == (ref.tenant_id, ref.project_id, ref.generation)
            and baseline.repo_sha
        ):
            verified, sha = True, baseline.repo_sha
            matches = [
                r for r in receipts if r.outcome in SUCCESS and r.baseline_id == current.baseline_id
            ]
            success = matches[-1] if matches else None
    since = [
        r
        for r in receipts
        if r.outcome != "in_flight" and (success is None or r.epoch > success.epoch)
    ]
    attempts = [r for r in since if not _skip_only(r)]
    failures = 0
    for r in reversed(attempts):
        if not _is_failure(r):
            break
        failures += 1
    retry_at = _finished(attempts[-1]) + backoff_after(failures) if failures else None
    owed = min((r.due_at for r in since if r.due_at is not None), default=None)
    return Local(
        project=project,
        has_current=current is not None,
        current_sha=sha,
        verified=verified,
        success=success,
        failures=failures,
        retry_at=retry_at,
        owed=owed,
    )


def due_state(local: Local, probe: Probe | None, now: datetime) -> Due | BackingOff | None:
    """Whether the project is due now, why and since when. ``probe`` is None
    for the local rule alone; a backing-off project is never due."""
    if local.retry_at is not None and now < local.retry_at:
        return BACKING_OFF
    natural: list[tuple[str, datetime]] = []
    if local.retry_at is not None:
        natural.append(("retry", local.retry_at))
    if not local.has_current:
        natural.append(("no_baseline", now))
    elif not local.verified:
        natural.append(("current_unverified", now))
    elif local.success is None:
        natural.append(("no_success_receipt", now))
    else:
        if _finished(local.success) + DAILY <= now:
            natural.append(("daily", _finished(local.success) + DAILY))
        if probe is not None:
            if probe.head is None:
                natural.append(("head_unknown", now))
            elif probe.head != local.current_sha:
                natural.append(("head_moved", now))
            if probe.roster_hash != local.success.roster_hash:
                natural.append(("roster_changed", now))
            if probe.direction_revision != local.success.direction_revision:
                natural.append(("direction_changed", now))
    if not natural:
        return None
    due_at = min([t for _, t in natural] + ([local.owed] if local.owed else []))
    return Due(
        project=local.project,
        due_at=due_at,
        reasons=tuple(code for code, _ in natural),
        last_success=_finished(local.success) if local.success is not None else None,
        overdue=now - due_at > CATCH_UP_TICK,
        failures=local.failures,
    )


def oldest_due_first(dues: Sequence[Due]) -> list[Due]:
    """Never refreshed first, then the oldest last success; a project that
    is retrying after a failure goes behind every other due project, so a
    failing project never holds the front of the queue."""
    floor = datetime.min.replace(tzinfo=UTC)
    return sorted(
        dues,
        key=lambda d: (
            d.failures > 0,
            d.last_success is not None,
            d.last_success or floor,
            d.due_at,
            d.project.ref.project_id,
        ),
    )


def probe_order(
    pool: Sequence[Local], everyone: Sequence[str], at: datetime, limit: int
) -> list[Local]:
    """Up to ``limit`` projects to probe. The walk starts at an offset into
    the tenant's whole enabled list (stable ids, not just this visit's pool)
    that moves by ``limit`` every tick, and takes pool members from there, so
    every position is covered at least once per ``ceil(len / limit)`` ticks
    without a stored cursor, however the pool changes between visits."""
    ids = sorted(set(everyone))
    if not pool or not ids:
        return []
    by_id = {x.project.ref.project_id: x for x in pool}
    tick = int(at.timestamp() // CATCH_UP_TICK.total_seconds())
    start = (tick * limit) % len(ids)
    walk = ids[start:] + ids[:start]
    return [by_id[i] for i in walk if i in by_id][:limit]


def _defer(store: Any, due: Due, now: datetime) -> bool:
    """Record that a due project waited, with its owed due time."""
    ref = due.project.ref
    claim = store.claim_refresh(
        tenant_id=ref.tenant_id, project_id=ref.project_id, generation=ref.generation,
        reason="catch_up", lease_seconds=60, now=now, due_at=due.due_at,
        overdue=now - due.due_at > CATCH_UP_TICK,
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
    refresh_for: Callable[[Project, Due, datetime], RefreshResult],
    eligible: Callable[[Project], bool],
    now: Callable[[], datetime] = lambda: datetime.now(tz=UTC),
    deadline: datetime | None = None,
    per_visit: int = PER_VISIT,
    max_probes: int = MAX_PROBES,
) -> VisitReport:
    """One catch-up visit over one tenant's enabled projects. Never raises.

    ``deadline`` is the visit's absolute end (the caller starts it before
    discovery); ``eligible`` re-reads the cohort and switch each time."""
    report = VisitReport()
    start = now()
    end = deadline or start + timedelta(seconds=VISIT_SECONDS)

    def left() -> float:
        return (end - now()).total_seconds()

    # ---- 1-2. local state and the local due rule ----------------------------------
    dues: list[Due] = []
    pool: list[Local] = []
    for i, p in enumerate(projects):
        if left() <= 0:
            report.unread = len(projects) - i
            break
        if not eligible(p):
            report.disabled += 1
            continue
        try:
            local = local_state(p, store)
        except Exception as e:  # noqa: BLE001 - an unreadable store is reported
            report.problems.append(safe_message(f"store: {type(e).__name__}: {e}"))
            continue
        report.read += 1
        state = due_state(local, None, now())
        if state == BACKING_OFF:
            report.backing_off += 1
        elif isinstance(state, Due):
            dues.append(state)
        else:
            pool.append(local)

    # ---- 3. probes, rotated, inside their share of the visit -----------------------
    share = max(0.0, (end - start).total_seconds()) * PROBE_SHARE
    probe_end = start + timedelta(seconds=share)
    # Each probe is capped at PROBE_SECONDS, so this many always fit; the
    # rotation moves by the same count, so the whole pool is covered in turn.
    limit = max(1, min(max_probes, int(share // PROBE_SECONDS)))
    chosen = probe_order(pool, [p.ref.project_id for p in projects], start, limit)
    report.unprobed = len(pool) - len(chosen)
    for i, local in enumerate(chosen):
        if (probe_end - now()).total_seconds() <= 0 or left() < MIN_REFRESH_SECONDS:
            report.unprobed += len(chosen) - i
            break
        if not eligible(local.project):
            report.disabled += 1
            continue
        fence = Fence(
            deadline=min(probe_end, now() + timedelta(seconds=PROBE_SECONDS)),
            now=now,
            holds=lambda: True,
        )
        try:
            probe = probe_for(local.project, fence)
        except Fenced:
            report.unprobed += 1
            continue
        except Exception as e:  # noqa: BLE001 - an unreadable probe is unknown
            report.problems.append(safe_message(f"probe: {type(e).__name__}: {e}"))
            probe = Probe(None, None, None)
        report.probed += 1
        state = due_state(local, probe, now())
        if isinstance(state, Due):
            dues.append(state)
    report.due = len(dues)

    # ---- 4. deferrals first (durable delay), then refreshes ------------------------
    queue = oldest_due_first(dues)
    selected, rest = queue[:per_visit], queue[per_visit:]

    def defer(due: Due) -> None:
        if left() <= 0:
            return
        if not eligible(due.project):
            report.disabled += 1
            return
        try:
            if _defer(store, due, now()):
                report.deferred.append(due.project.ref.project_id)
                report.overdue += int(now() - due.due_at > CATCH_UP_TICK)
        except Exception as e:  # noqa: BLE001 - reported, never raised
            report.problems.append(safe_message(f"defer: {type(e).__name__}: {e}"))

    for due in rest:
        defer(due)
    for due in selected:
        if left() < MIN_REFRESH_SECONDS:
            defer(due)
            continue
        if not eligible(due.project):
            report.disabled += 1
            continue
        report.overdue += int(now() - due.due_at > CATCH_UP_TICK)
        try:
            result = refresh_for(due.project, due, end)
        except Exception as e:  # noqa: BLE001 - one project's failure is its own
            result = RefreshResult("failed", "internal", safe_message(f"{type(e).__name__}: {e}"))
        report.results.append((due.project.ref.project_id, result))
    return report


__all__ = [
    "BACKING_OFF",
    "BACKOFF",
    "DAILY",
    "MAX_PROBES",
    "PER_VISIT",
    "VISIT_SECONDS",
    "Due",
    "Local",
    "Probe",
    "Project",
    "VisitReport",
    "backoff_after",
    "due_state",
    "local_state",
    "oldest_due_first",
    "probe_order",
    "run_visit",
]
