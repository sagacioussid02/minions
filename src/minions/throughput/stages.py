"""T-1a: the stage read (openspec throughput-value, read-only).

How long an approved order takes to become a merged and released change,
measured only from authoritative times and exact identity. The grain is
plan, order, attempt, PR, merge and release, joined on canonical tenant and
project as well as each record's own ids.

What the records prove today, and nothing more:

- approval: the decision's ``resolved_at``, but only while its status is
  ``approved``. Every later status change re-stamps ``resolved_at`` (an
  ``executed`` decision carries the time it was marked executed), so for any
  other status the approval time is unknown.
- merge: GitHub's ``merged_at`` as synced onto the run, for the PR named by
  the run's own canonical PR URL. The repository the order was meant for at
  merge time is not recorded anywhere, so a merge's identity is ``proven``
  only when a run carries its bound repository and it matches the URL. Today
  no record does, so every merge is ``unproven`` (or ``unverified`` when the
  URL is not a canonical PR on its number, or was flagged as a foreign repo)
  and is reported as an observation, never as a measured merge.

Never used as event times: the execute pass's ``claimed_at`` (a pass is
tenant- or project-wide and proves no order was picked), the run's
``completed_at`` (its last save, rewritten by repairs, not the PR-open or
review-ready time), mirrored run-event times, and the current manifest's
deploy target (it cannot prove a historical release was not applicable).
The queue, crew-ready and review spans therefore stay ``unknown`` until the
typed stage receipts (T-1b) record them. Release needs an exact successful
deploy of a proven merge's SHA; release figures are a measurement only, not
delivery proof (the release and QA amendment is a separate spec).

Every value is measured, ``unknown``, ``not_applicable``, ``censored`` (not
finished as of the read) or ``invalid`` (impossible chronology), and each
state is counted. Missing is never zero.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal

State = Literal["measured", "unknown", "not_applicable", "censored", "invalid"]
STATES: tuple[State, ...] = ("measured", "unknown", "not_applicable", "censored", "invalid")
Identity = Literal["none", "unverified", "unproven", "proven"]

#: The stages reported, in chain order.
STAGES = (
    "queue",  # approval -> the claim of this exact order
    "to_crew_ready",  # approval -> the attempt that opened the PR was review-ready
    "crew_ready_to_merge",  # review-ready -> GitHub merged_at
    "approval_to_merge",
    "release",  # merge -> a successful deploy of the exact merge SHA
)

#: The disjoint classes of the spec, in precedence order.
CLASSES = (
    "owner_held",
    "attempt_failed",
    "retry_wait",
    "active",
    "waiting",
    "pending",
    "unknown",
)

APPROVED = ("approved", "executed")
#: Task statuses after which an order does no more work.
ORDER_ENDED = ("done", "cancelled")
ENDED_WITHOUT_RUNNING = ("rejected", "withdrawn", "timed_out", "cancelled")

_NO_CLAIM = "no record ties an execute pass to this order (passes are tenant- or project-wide)"
_NO_READY = "the run's completed_at is its last save, not the PR-open or review-ready time"
_PR_URL = re.compile(r"https://github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/pull/(\d+)/?")


@dataclass(frozen=True)
class Plan:
    decision_id: str
    tenant_id: str
    project: str
    status: str
    resolved_at: datetime | None


@dataclass(frozen=True)
class Order:
    task_id: str
    decision_id: str
    tenant_id: str
    project: str
    status: str | None = None


@dataclass(frozen=True)
class Run:
    """An engineer run record (last write wins per decision and task)."""

    decision_id: str
    task_id: str | None
    tenant_id: str
    project: str
    completed_at: datetime | None
    skipped: bool = False
    dry_run: bool = False
    pr_number: int | None = None
    pr_state: str | None = None
    merged_at: datetime | None = None
    merge_sha: str | None = None
    pr_url: str | None = None
    pr_url_unverified: str | None = None
    #: The row's own composite-key column; must equal ``task_id`` exactly
    #: (an empty key is a taskless row, never a match).
    task_key: str = ""
    #: The repository the order was bound to when the run saved. Not
    #: recorded on any row today, so the loader passes None.
    bound_repo: str | None = None
    #: Why a source time or field on the row could not be read (naive or
    #: malformed time, wrong type); the row's order is then invalid.
    bad_field: str = ""


@dataclass(frozen=True)
class PassClaim:
    """A claimed execute pass (the job table). ``project`` None is a
    tenant-wide pass. Reported as pass counts only, never as an order's
    queue time."""

    tenant_id: str
    project: str | None
    claimed_at: datetime


@dataclass(frozen=True)
class Deploy:
    tenant_id: str
    project: str
    merge_sha: str
    status: str
    environment: str = "production"
    deployed_at: datetime | None = None


@dataclass(frozen=True)
class Value:
    state: State
    seconds: float | None = None
    why: str = ""


@dataclass
class Chain:
    tenant_id: str
    project: str
    decision_id: str
    task_id: str
    approved_at: datetime | None
    pr_number: int | None = None
    pr_repo: str | None = None
    pr_state: str | None = None
    identity: Identity = "none"
    #: The run record's last save: an observation, never a stage boundary.
    run_saved_at: datetime | None = None
    observed_merged_at: datetime | None = None
    merge_proof: str = "none"  # "none" | "time_only" | "exact"
    #: The picked PR was closed without merging: an observation only (the
    #: order may have been requeued).
    pr_closed: bool = False
    #: The order's task status when it is one after which no work runs.
    order_ended: str | None = None
    #: A run for this order exists whose row key does not match it, so
    #: which attempt belongs here is unknown.
    run_identity_unknown: bool = False
    stages: dict[str, Value] = field(default_factory=dict)
    intervals: dict[str, float] = field(default_factory=dict)
    invalid: str = ""


@dataclass
class Report:
    as_of: datetime
    scope: str
    chains: list[Chain]
    taskless_plans: int = 0
    ended_without_running: int = 0
    shared_prs: int = 0
    inconsistent_runs: int = 0
    invalid_source_rows: int = 0
    release_targets: dict[str, str] = field(default_factory=dict)
    passes_tenant_wide: int = 0
    passes_project: int = 0

    def counts(self, stage: str) -> dict[str, int]:
        c = Counter(ch.stages[stage].state for ch in self.chains if stage in ch.stages)
        return {s: c.get(s, 0) for s in STATES}

    def stats(self, stage: str) -> dict[str, float | int | None]:
        """Median and p90 over the measured cohort only, with its size."""
        vals = sorted(
            v.seconds
            for ch in self.chains
            if (v := ch.stages.get(stage)) is not None
            and v.state == "measured"
            and v.seconds is not None
        )
        return {"n": len(vals), "median_s": _q(vals, 0.5), "p90_s": _q(vals, 0.9)}

    def interval_totals(self) -> dict[str, float]:
        out = dict.fromkeys(CLASSES, 0.0)
        for ch in self.chains:
            for k, v in ch.intervals.items():
                out[k] += v
        return out

    def merges(self) -> int:
        """Distinct verified merges: a measured approval-to-merge on a proven
        PR. A PR shared by two orders is one merge."""
        return len(
            {
                (ch.tenant_id, ch.pr_repo, ch.pr_number)
                for ch in self.chains
                if ch.stages.get("approval_to_merge", Value("unknown")).state == "measured"
            }
        )

    def observed_merges(self) -> dict[str, int]:
        """Distinct merges seen on a run but not verified, by why."""
        seen: dict[tuple[str, ...], str] = {}
        for ch in self.chains:
            if ch.observed_merged_at is None:
                continue
            v = ch.stages.get("approval_to_merge", Value("unknown"))
            if v.state == "measured":
                continue
            if v.state == "invalid":
                reason = "invalid"
            elif v.state == "censored":
                reason = "after_cutoff"
            elif ch.identity != "proven":
                reason = ch.identity
            else:
                reason = "no_approval_time"
            seen.setdefault(_pr_key(ch), reason)
        return dict(sorted(Counter(seen.values()).items()))

    def closed_prs(self) -> int:
        return len({_pr_key(ch) for ch in self.chains if ch.pr_closed})

    def orders_ended(self) -> dict[str, int]:
        """Orders whose task ended without a verified merge, by status."""
        c = Counter(
            ch.order_ended
            for ch in self.chains
            if ch.order_ended is not None
            and ch.stages.get("approval_to_merge", Value("unknown")).state != "measured"
        )
        return dict(sorted(c.items()))


def _pr_key(ch: Chain) -> tuple[str, ...]:
    """One PR's identity. Only a canonical, unflagged URL can be shared or
    deduplicated; anything else stays one observation per order."""
    if ch.identity in ("proven", "unproven") and ch.pr_repo is not None:
        return ("pr", ch.tenant_id, ch.pr_repo, str(ch.pr_number))
    return ("order", ch.tenant_id, ch.project, ch.decision_id, ch.task_id)


def _q(vals: Sequence[float], q: float) -> float | None:
    if not vals:
        return None
    i = min(len(vals) - 1, max(0, round(q * (len(vals) - 1))))
    return vals[i]


def _span(start: datetime | None, end: datetime | None, as_of: datetime) -> Value:
    if start is None:
        return Value("unknown", why="no authoritative start")
    if end is None:
        return Value("censored", why="not finished as of the read")
    if end < start:
        return Value("invalid", why="ends before it starts")
    if end > as_of:
        return Value("censored", why="after the read's cutoff")
    return Value("measured", (end - start).total_seconds())


def _key(*parts: object) -> tuple[str, ...]:
    return tuple(str(p) for p in parts)


def canonical_pr(url: str | None) -> tuple[str, int] | None:
    """(owner/repo lower-cased, number) of a canonical GitHub PR URL."""
    m = _PR_URL.fullmatch((url or "").strip())
    if m is None:
        return None
    return f"{m.group(1)}/{m.group(2)}".lower(), int(m.group(3))


def _identity(run: Run) -> tuple[Identity, str | None]:
    canon = canonical_pr(run.pr_url)
    if run.pr_url_unverified or canon is None or canon[1] != run.pr_number:
        return "unverified", canon[0] if canon else None
    bound = (run.bound_repo or "").strip().lower().removesuffix(".git")
    if bound and bound == canon[0]:
        return "proven", canon[0]
    return "unproven", canon[0]


def build_chains(
    *,
    plans: Iterable[Plan],
    orders: Iterable[Order],
    runs: Iterable[Run],
    claims: Iterable[PassClaim],
    deploys: Iterable[Deploy],
    release_by_project: Mapping[tuple[str, str], str],
    as_of: datetime,
    scope: str,
) -> Report:
    """Build every order's chain from already-scoped records.

    ``release_by_project`` is the current manifest's deploy target, reported
    as context only: it never decides a historical release state."""
    plan_list = list(plans)
    by_plan = {_key(p.tenant_id, p.project, p.decision_id): p for p in plan_list}
    order_list = [o for o in orders if _key(o.tenant_id, o.project, o.decision_id) in by_plan]
    with_orders = {_key(o.tenant_id, o.project, o.decision_id) for o in order_list}
    report = Report(as_of=as_of, scope=scope, chains=[])
    runs_by_order: dict[tuple[str, ...], list[Run]] = {}
    unmatched: set[tuple[str, ...]] = set()
    bad: dict[tuple[str, ...], str] = {}
    for r in runs:
        if r.dry_run or r.task_id is None:
            continue
        k = _key(r.tenant_id, r.project, r.decision_id, r.task_id)
        if r.bad_field:
            # The row's own key column names its order even when a payload
            # field (the task id included) cannot be read.
            report.invalid_source_rows += 1
            own = _key(r.tenant_id, r.project, r.decision_id, r.task_key) if r.task_key else k
            bad.setdefault(own, r.bad_field)
            continue
        if r.task_key != r.task_id:
            report.inconsistent_runs += 1  # the row's key and payload disagree
            unmatched.add(k)
            continue
        runs_by_order.setdefault(k, []).append(r)
    for c in claims:
        if c.project is None:
            report.passes_tenant_wide += 1
        else:
            report.passes_project += 1
    good_deploys = {
        _key(d.tenant_id, d.project, d.merge_sha): d
        for d in deploys
        if d.status == "healthy" and d.environment == "production"
    }
    report.release_targets = {f"{t}/{p}": v for (t, p), v in sorted(release_by_project.items())}
    report.ended_without_running = sum(1 for p in plan_list if p.status in ENDED_WITHOUT_RUNNING)
    report.taskless_plans = sum(
        1
        for p in plan_list
        if p.status in APPROVED and _key(p.tenant_id, p.project, p.decision_id) not in with_orders
    )
    pr_orders: Counter[tuple[str, ...]] = Counter()
    for o in order_list:
        plan = by_plan[_key(o.tenant_id, o.project, o.decision_id)]
        if plan.status not in APPROVED:
            continue
        # Only an approved decision still carries its approval time.
        approved_at = plan.resolved_at if plan.status == "approved" else None
        ch = Chain(o.tenant_id, o.project, o.decision_id, o.task_id, approved_at)
        okey = _key(o.tenant_id, o.project, o.decision_id, o.task_id)
        ch.order_ended = o.status if o.status in ORDER_ENDED else None
        ch.run_identity_unknown = okey in unmatched
        mine = runs_by_order.get(okey, [])
        opened = [r for r in mine if not r.skipped and r.pr_number is not None and r.completed_at]
        merged = [r for r in opened if r.pr_state == "merged" and r.merged_at is not None]
        # The merged PR's own attempt, never a sibling's.
        pool = merged or opened
        run = min(pool, key=lambda r: r.completed_at or as_of) if pool else None
        if run is not None:
            ch.pr_number = run.pr_number
            ch.pr_state = run.pr_state
            ch.identity, ch.pr_repo = _identity(run)
            ch.run_saved_at = run.completed_at
            if run.pr_state == "merged" and run.merged_at is not None:
                ch.observed_merged_at = run.merged_at
                ch.merge_proof = "exact" if run.merge_sha else "time_only"
            ch.pr_closed = run.pr_state == "closed" and ch.observed_merged_at is None
            pr_orders[_pr_key(ch)] += 1
        ch.stages["queue"] = Value("unknown", why=_NO_CLAIM)
        ch.stages["to_crew_ready"] = Value("unknown", why=_NO_READY)
        ch.stages["crew_ready_to_merge"] = Value("unknown", why=_NO_READY)
        ch.stages["approval_to_merge"] = _to_merge(ch, as_of)
        ch.stages["release"] = _release(ch, run, good_deploys, as_of)
        ch.invalid = bad.get(okey) or _chronology(ch)
        if ch.invalid:
            ch.stages = {s: Value("invalid", why=ch.invalid) for s in STAGES}
        else:
            ch.intervals = _intervals(ch, as_of)
        report.chains.append(ch)
    report.shared_prs = sum(1 for k, n in pr_orders.items() if n > 1 and k[0] == "pr")
    return report


def _to_merge(ch: Chain, as_of: datetime) -> Value:
    if ch.run_identity_unknown:
        return Value("unknown", why="a run for this order has no matching row key")
    if ch.observed_merged_at is None:
        if ch.order_ended is not None:
            return Value(
                "unknown", why=f"order {ch.order_ended} with no observed merge; end not recorded"
            )
        if ch.approved_at is None:
            return Value("unknown", why="no authoritative approval time")
        return Value("censored", why="not merged as of the read")
    if ch.observed_merged_at > as_of:
        return Value("censored", why="after the read's cutoff")
    if ch.identity != "proven":
        return Value(
            "unknown", why=f"merge identity {ch.identity}: repository at merge not recorded"
        )
    return _span(ch.approved_at, ch.observed_merged_at, as_of)


def _release(
    ch: Chain, run: Run | None, deploys: Mapping[tuple[str, ...], Deploy], as_of: datetime
) -> Value:
    if ch.run_identity_unknown:
        return Value("unknown", why="a run for this order has no matching row key")
    if ch.observed_merged_at is None:
        if ch.order_ended is not None:
            return Value("unknown", why=f"order {ch.order_ended} with no observed merge")
        return Value("censored", why="not merged as of the read")
    if ch.identity != "proven":
        return Value("unknown", why="the merge is not proven, so no release can be joined")
    if run is None or not run.merge_sha:
        return Value("unknown", why="no merge SHA, so no deploy can be joined")
    dep = deploys.get(_key(ch.tenant_id, ch.project, run.merge_sha))
    if dep is None or dep.deployed_at is None:
        return Value("unknown", why="no successful deploy of the exact merge SHA")
    return _span(ch.observed_merged_at, dep.deployed_at, as_of)


def _chronology(ch: Chain) -> str:
    """The causal edge this read can check from authoritative times."""
    a, m = ch.approved_at, ch.observed_merged_at
    if a is not None and m is not None and m < a:
        return "merged before approval"
    return ""


def _intervals(ch: Chain, as_of: datetime) -> dict[str, float]:
    """The disjoint split, as far as authoritative times reach. No record
    tells waiting, active, failed, retry, owner-held and review time apart
    yet, so a measured approval-to-merge is all ``unknown``; an order whose
    task is still open is ``pending`` up to the read (a closed PR alone does
    not end it). An ended order, one with no approval time, or one whose
    runs cannot be matched accrues nothing: its end is not recorded."""
    out = dict.fromkeys(CLASSES, 0.0)
    if ch.approved_at is None or ch.order_ended is not None or ch.run_identity_unknown:
        return out
    v = ch.stages.get("approval_to_merge")
    if v is not None and v.state == "measured" and v.seconds is not None:
        out["unknown"] += v.seconds
    elif ch.observed_merged_at is None:
        out["pending"] += max(0.0, (as_of - ch.approved_at).total_seconds())
    return out


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v is not None else None


def to_json(report: Report) -> dict[str, Any]:
    """The whole report envelope: the same facts as ``render``."""
    chains = []
    for ch in report.chains:
        d = asdict(ch)
        for k in ("approved_at", "run_saved_at", "observed_merged_at"):
            d[k] = _iso(getattr(ch, k))
        chains.append(d)
    return {
        "as_of": report.as_of.isoformat(),
        "scope": report.scope,
        "orders": len(report.chains),
        "verified_merges": report.merges(),
        "observed_unverified_merges": report.observed_merges(),
        "orders_ended_without_verified_merge": report.orders_ended(),
        "closed_prs_observed": report.closed_prs(),
        "shared_prs": report.shared_prs,
        "taskless_plans": report.taskless_plans,
        "ended_without_running": report.ended_without_running,
        "inconsistent_runs": report.inconsistent_runs,
        "invalid_source_rows": report.invalid_source_rows,
        "execute_passes": {
            "tenant_wide": report.passes_tenant_wide,
            "project": report.passes_project,
        },
        "current_release_targets": report.release_targets,
        "stages": {s: {"counts": report.counts(s), **report.stats(s)} for s in STAGES},
        "interval_totals_s": report.interval_totals(),
        "note": "a measurement only, not delivery proof",
        "chains": chains,
    }


def render(report: Report) -> list[str]:
    """Plain lines for the CLI."""
    observed = report.observed_merges()
    ended = report.orders_ended()
    lines = [
        f"Stage read for {report.scope}, as of {report.as_of.isoformat()}",
        f"orders {len(report.chains)}, verified merges {report.merges()}, "
        "observed but unverified merges "
        + (", ".join(f"{k} {v}" for k, v in observed.items()) or "0")
        + f", PRs shared by more than one order {report.shared_prs}",
        "orders ended without a verified merge "
        + (", ".join(f"{k} {v}" for k, v in ended.items()) or "0")
        + f", closed PRs observed {report.closed_prs()}",
        f"approved plans with no orders (taskless) {report.taskless_plans}, "
        f"plans that ended without running {report.ended_without_running}, "
        f"runs whose key and task disagree {report.inconsistent_runs}, "
        f"rows with unreadable times or fields {report.invalid_source_rows}",
        f"execute passes claimed: tenant-wide {report.passes_tenant_wide}, "
        f"project {report.passes_project} (not attributed to any order)",
    ]
    for stage in STAGES:
        c = report.counts(stage)
        st = report.stats(stage)
        med = "-" if st["median_s"] is None else f"{float(st['median_s']) / 3600:.2f}h"
        p90 = "-" if st["p90_s"] is None else f"{float(st['p90_s']) / 3600:.2f}h"
        lines.append(
            f"{stage}: median {med}, p90 {p90} over n={st['n']} measured; "
            + ", ".join(f"{k} {v}" for k, v in c.items())
        )
    totals = report.interval_totals()
    lines.append(
        "disjoint time (hours): " + ", ".join(f"{k} {v / 3600:.1f}" for k, v in totals.items())
    )
    if report.release_targets:
        lines.append(
            "current deploy targets (context only, not historical release proof): "
            + ", ".join(f"{k} {v}" for k, v in report.release_targets.items())
        )
    lines.append(
        "Unknown spans wait on per-order receipts; release figures are a measurement, "
        "not delivery proof."
    )
    return lines
