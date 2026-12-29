"""T-1a: the stage read (openspec throughput-value, read-only).

How long an approved order takes to become a merged and released change,
measured only from authoritative times. The grain is plan, order, attempt,
PR, merge and release, joined on canonical tenant and project as well as each
record's own ids.

What counts as an authoritative time here, and nothing else:

- approval: the decision's ``resolved_at`` when it was approved;
- the execute pass that picked the project up: the job table's ``claimed_at``;
- crew-ready: the engineer run's own ``completed_at`` for the attempt that
  opened the order's PR;
- merge: GitHub's ``merged_at`` as synced onto that run, for that PR.

Run-event times are mirrored from record writes, so they are observations
(``observed_at``) and are never used as event times. Engineer run records
are last-write-wins, so earlier attempts are not provable from them; the
spans between the pass claim and crew-ready, and from crew-ready to merge,
stay ``unknown`` in the disjoint split until the typed stage receipts (T-1b)
record them. A merge is ``time_only`` without its merge commit SHA, and
release needs an exact successful deploy of that SHA, so a merge without a
SHA can never be released here. Release figures are a measurement only, not
delivery proof (the release and QA amendment is a separate spec).

Every value is measured, ``unknown``, ``not_applicable``, ``censored`` (not
finished as of the read) or ``invalid`` (impossible chronology), and each
state is counted. Missing is never zero.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

State = Literal["measured", "unknown", "not_applicable", "censored", "invalid"]
STATES: tuple[State, ...] = ("measured", "unknown", "not_applicable", "censored", "invalid")

#: The stages reported, in chain order.
STAGES = (
    "queue",  # approval -> the execute pass that picked the project up
    "to_crew_ready",  # approval -> the attempt that opened the PR completed
    "crew_ready_to_merge",  # that completion -> GitHub merged_at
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
ENDED_WITHOUT_RUNNING = ("rejected", "withdrawn", "timed_out", "cancelled")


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


@dataclass(frozen=True)
class PassClaim:
    """A claimed execute pass for one project (the job table)."""

    tenant_id: str
    project: str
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
    crew_ready_at: datetime | None = None
    merged_at: datetime | None = None
    merge_proof: str = "none"  # "none" | "time_only" | "exact"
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
        """Distinct merged PRs: a PR shared by two orders is one merge."""
        return len(
            {
                (ch.tenant_id, ch.project, ch.pr_number)
                for ch in self.chains
                if ch.merged_at is not None and ch.pr_number is not None
            }
        )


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
    """Build every order's chain from already-scoped records."""
    plan_list = list(plans)
    by_plan = {_key(p.tenant_id, p.project, p.decision_id): p for p in plan_list}
    order_list = [o for o in orders if _key(o.tenant_id, o.project, o.decision_id) in by_plan]
    with_orders = {_key(o.tenant_id, o.project, o.decision_id) for o in order_list}
    runs_by_order: dict[tuple[str, ...], list[Run]] = {}
    for r in runs:
        if r.dry_run or r.task_id is None:
            continue
        runs_by_order.setdefault(_key(r.tenant_id, r.project, r.decision_id, r.task_id), []).append(
            r
        )
    claims_by_project: dict[tuple[str, ...], list[datetime]] = {}
    for c in claims:
        claims_by_project.setdefault(_key(c.tenant_id, c.project), []).append(c.claimed_at)
    for v in claims_by_project.values():
        v.sort()
    good_deploys = {
        _key(d.tenant_id, d.project, d.merge_sha): d
        for d in deploys
        if d.status == "healthy" and d.environment == "production"
    }

    report = Report(as_of=as_of, scope=scope, chains=[])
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
        approved_at = plan.resolved_at
        ch = Chain(o.tenant_id, o.project, o.decision_id, o.task_id, approved_at)
        mine = runs_by_order.get(_key(o.tenant_id, o.project, o.decision_id, o.task_id), [])
        opened = [r for r in mine if not r.skipped and r.pr_number is not None and r.completed_at]
        merged = [r for r in opened if r.pr_state == "merged" and r.merged_at is not None]
        # The merged PR's own attempt, never a sibling's: a PR that never
        # merged does not lend its open time to the one that did.
        pool = merged or opened
        run = min(pool, key=lambda r: r.completed_at or as_of) if pool else None
        if run is not None:
            ch.pr_number = run.pr_number
            ch.crew_ready_at = run.completed_at
            if run.pr_state == "merged" and run.merged_at is not None:
                ch.merged_at = run.merged_at
                ch.merge_proof = "exact" if run.merge_sha else "time_only"
            pr_orders[_key(o.tenant_id, o.project, run.pr_number)] += 1
        claim = next(
            (
                t
                for t in claims_by_project.get(_key(o.tenant_id, o.project), [])
                if approved_at is not None and t >= approved_at
            ),
            None,
        )
        if claim is not None and ch.crew_ready_at is not None and claim > ch.crew_ready_at:
            claim = None  # a pass after the work was done did not pick it up
        ch.stages["queue"] = _span(approved_at, claim, as_of)
        ch.stages["to_crew_ready"] = _span(approved_at, ch.crew_ready_at, as_of)
        ch.stages["crew_ready_to_merge"] = (
            _span(ch.crew_ready_at, ch.merged_at, as_of)
            if ch.crew_ready_at is not None
            else Value("censored" if run is None else "unknown", why="no crew-ready yet")
        )
        ch.stages["approval_to_merge"] = _span(approved_at, ch.merged_at, as_of)
        ch.stages["release"] = _release(ch, run, good_deploys, release_by_project, as_of)
        ch.invalid = _chronology(ch)
        if ch.invalid:
            ch.stages = {s: Value("invalid", why=ch.invalid) for s in STAGES}
        else:
            ch.intervals = _intervals(ch, claim, as_of)
        report.chains.append(ch)
    report.shared_prs = sum(1 for n in pr_orders.values() if n > 1)
    return report


def _release(
    ch: Chain,
    run: Run | None,
    deploys: Mapping[tuple[str, ...], Deploy],
    release_by_project: Mapping[tuple[str, str], str],
    as_of: datetime,
) -> Value:
    need = release_by_project.get((ch.tenant_id, ch.project), "unknown")
    if need == "not_applicable":
        return Value("not_applicable", why="the project does not deploy")
    if ch.merged_at is None:
        return Value("censored", why="not merged as of the read")
    if run is None or not run.merge_sha:
        return Value("unknown", why="no merge SHA, so no deploy can be joined")
    dep = deploys.get(_key(ch.tenant_id, ch.project, run.merge_sha))
    if dep is None or dep.deployed_at is None:
        return Value("unknown", why="no successful deploy of the exact merge SHA")
    return _span(ch.merged_at, dep.deployed_at, as_of)


def _chronology(ch: Chain) -> str:
    """The causal edges this read can check."""
    a, r, m = ch.approved_at, ch.crew_ready_at, ch.merged_at
    if a is not None and r is not None and r < a:
        return "crew-ready before approval"
    if a is not None and m is not None and m < a:
        return "merged before approval"
    if r is not None and m is not None and m < r:
        return "merged before the attempt that opened it completed"
    return ""


def _intervals(ch: Chain, claim: datetime | None, as_of: datetime) -> dict[str, float]:
    """The disjoint split, as far as authoritative times reach: approval to
    the pass claim is waiting; past that the records cannot tell active,
    failed, retry, owner-held and review time apart, so it is unknown; an
    unfinished chain's tail up to the read is pending."""
    out = dict.fromkeys(CLASSES, 0.0)
    if ch.approved_at is None:
        return out
    end = ch.merged_at if ch.merged_at is not None and ch.merged_at <= as_of else None
    stop = end or as_of
    if claim is not None and claim <= stop:
        out["waiting"] += (claim - ch.approved_at).total_seconds()
        start = claim
    else:
        start = ch.approved_at
    if end is None:
        out["pending"] += max(0.0, (stop - start).total_seconds())
    else:
        out["unknown"] += max(0.0, (stop - start).total_seconds())
    return out


def render(report: Report) -> list[str]:
    """Plain lines for the CLI."""
    lines = [
        f"Stage read for {report.scope}, as of {report.as_of.isoformat()}",
        f"orders {len(report.chains)}, distinct merged PRs {report.merges()}, "
        f"PRs shared by more than one order {report.shared_prs}",
        f"approved plans with no orders (taskless) {report.taskless_plans}, "
        f"plans that ended without running {report.ended_without_running}",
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
    lines.append(
        "Merges without a recorded merge SHA are time-only; release figures are a "
        "measurement, not delivery proof."
    )
    return lines
