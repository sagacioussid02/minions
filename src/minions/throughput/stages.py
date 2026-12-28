"""Where an approved order's time goes (#751 item 1).

Read-only: stage times are derived from receipts the system already writes,
never estimated. An order is one approved decision, followed through:

- **owner approval**: proposed (decision created) to approved (resolved);
- **queue**: approved to the first engineer run starting (machinery);
- **build**: first run start to its PR opening (``pr.opened`` event);
- **review**: PR opened to merged (the merge run that succeeded on that PR);
- **deploy**: merged to a verified deployment of that PR, where one is
  recorded.

Time in engineer runs that ended failed is reported apart as failure time.
A stage whose two ends are not both recorded is ``unknown``, counted, and
never filled in: "measure before optimizing" means saying what we can't see.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

STAGES: tuple[str, ...] = ("owner_approval", "queue", "build", "review", "deploy")
STAGE_LABELS: dict[str, str] = {
    "owner_approval": "owner approval",
    "queue": "queue (approved → first run)",
    "build": "build (run → PR opened)",
    "review": "review and CI (PR → merged)",
    "deploy": "deploy (merged → verified)",
}
APPROVED = frozenset({"approved", "executed"})
_PR = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/(\d+)")


@dataclass(frozen=True)
class DecisionTimes:
    decision_id: str
    project: str
    status: str
    created_at: datetime
    resolved_at: datetime | None
    type: str = "feature"


@dataclass(frozen=True)
class RunEvent:
    at: datetime
    step: str
    status: str
    text: str = ""


@dataclass(frozen=True)
class RunTimes:
    decision_id: str
    state: str
    started_at: datetime | None
    finished_at: datetime | None
    events: tuple[RunEvent, ...] = ()


@dataclass(frozen=True)
class MergeTimes:
    pr_url: str
    state: str
    finished_at: datetime | None


@dataclass(frozen=True)
class DeployTimes:
    project: str
    pr_number: int | None
    verified_at: datetime | None


@dataclass
class OrderStages:
    decision_id: str
    project: str
    approved_at: datetime | None
    type: str = "feature"
    prs: list[str] = field(default_factory=list)
    seconds: dict[str, float | None] = field(default_factory=dict)
    failure_seconds: float = 0.0
    failed_runs: int = 0

    @property
    def merged(self) -> bool:
        return self.seconds.get("review") is not None


def _span(a: datetime | None, b: datetime | None) -> float | None:
    if a is None or b is None or b < a:
        return None
    return (b - a).total_seconds()


def _pr_number(url: str) -> int | None:
    m = _PR.search(url)
    return int(m.group(1)) if m else None


def order_stages(
    decisions: Iterable[DecisionTimes],
    runs: Iterable[RunTimes],
    merges: Iterable[MergeTimes],
    deploys: Iterable[DeployTimes] = (),
) -> list[OrderStages]:
    """One row per approved decision, oldest approval first."""
    by_decision: dict[str, list[RunTimes]] = {}
    for r in runs:
        by_decision.setdefault(r.decision_id, []).append(r)
    merged_at: dict[str, datetime] = {}
    for mg in merges:
        if mg.state == "succeeded" and mg.finished_at is not None:
            prev = merged_at.get(mg.pr_url)
            merged_at[mg.pr_url] = mg.finished_at if prev is None else min(prev, mg.finished_at)
    deployed: dict[tuple[str, int], datetime] = {}
    for dp in deploys:
        if dp.pr_number is None or dp.verified_at is None:
            continue
        key = (dp.project, dp.pr_number)
        prev_d = deployed.get(key)
        deployed[key] = dp.verified_at if prev_d is None else min(prev_d, dp.verified_at)

    out: list[OrderStages] = []
    for d in decisions:
        if d.status not in APPROVED or d.resolved_at is None:
            continue
        rs = by_decision.get(d.decision_id, [])
        starts = [r.started_at for r in rs if r.started_at is not None]
        claimed = min(starts) if starts else None
        opened: list[tuple[datetime, str]] = []
        for r in rs:
            for e in r.events:
                if e.step == "pr.opened":
                    found = _PR.search(e.text)
                    if found:
                        opened.append((e.at, found.group(0)))
        opened.sort()
        pr_at = opened[0][0] if opened else None
        urls = list(dict.fromkeys(u for _, u in opened))
        merges_at = [merged_at[u] for u in urls if u in merged_at]
        merge_at = min(merges_at) if merges_at else None
        dep = [
            deployed[(d.project, n)]
            for n in (_pr_number(u) for u in urls)
            if n is not None and (d.project, n) in deployed
        ]
        failed = [r for r in rs if r.state == "failed"]
        row = OrderStages(
            decision_id=d.decision_id,
            project=d.project,
            approved_at=d.resolved_at,
            type=d.type,
            prs=urls,
            failure_seconds=sum(_span(r.started_at, r.finished_at) or 0.0 for r in failed),
            failed_runs=len(failed),
        )
        row.seconds = {
            "owner_approval": _span(d.created_at, d.resolved_at),
            "queue": _span(d.resolved_at, claimed),
            "build": _span(claimed, pr_at),
            "review": _span(pr_at, merge_at),
            "deploy": _span(merge_at, min(dep) if dep else None),
        }
        out.append(row)
    out.sort(key=lambda o: (o.approved_at is None, o.approved_at))
    return out


@dataclass(frozen=True)
class StageSummary:
    stage: str
    known: int
    unknown: int
    median_s: float | None
    p90_s: float | None


def _p90(xs: Sequence[float]) -> float:
    if len(xs) == 1:
        return xs[0]
    return statistics.quantiles(xs, n=10, method="inclusive")[-1]


def summarize(rows: Sequence[OrderStages]) -> list[StageSummary]:
    out: list[StageSummary] = []
    for st in STAGES:
        xs = sorted(v for r in rows if (v := r.seconds.get(st)) is not None)
        out.append(
            StageSummary(
                stage=st,
                known=len(xs),
                unknown=len(rows) - len(xs),
                median_s=statistics.median(xs) if xs else None,
                p90_s=_p90(xs) if xs else None,
            )
        )
    return out


def human(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    s = int(seconds)
    if s < 120:
        return f"{s}s"
    if s < 2 * 3600:
        return f"{s // 60}m"
    if s < 2 * 86400:
        return f"{s / 3600:.1f}h"
    return f"{s / 86400:.1f}d"


#: How the report names a decision type: a sprint order, a fix (mostly the
#: crew's own PR repairs) and anything else approved for execution.
TYPE_LABELS: dict[str, str] = {"feature": "sprint orders", "bug": "fixes and PR repairs"}


def render(rows: Sequence[OrderStages], *, title: str) -> str:
    out = [title]
    for t in sorted({r.type for r in rows}, key=lambda t: (t not in TYPE_LABELS, t)):
        group = [r for r in rows if r.type == t]
        out.append(_render_group(group, TYPE_LABELS.get(t, f"{t} orders")))
    if not rows:
        out.append("no approved orders in this window")
    return "\n".join(out)


def _render_group(rows: Sequence[OrderStages], label: str) -> str:
    lines = [f"{label}: {len(rows)} approved, {sum(r.merged for r in rows)} merged"]
    for s in summarize(rows):
        lines.append(
            f"  {STAGE_LABELS[s.stage]}: median {human(s.median_s)}, p90 {human(s.p90_s)}"
            f" ({s.known} measured, {s.unknown} unknown)"
        )
    fail = sum(r.failure_seconds for r in rows)
    runs = sum(r.failed_runs for r in rows)
    lines.append(f"  failed engineer runs: {runs}, time in them: {human(fail) if runs else '0s'}")
    return "\n".join(lines)


def rows_from_mapping(raw: Mapping[str, Any]) -> list[OrderStages]:
    """Build rows from the reader's dict of record lists (see read.py)."""
    return order_stages(
        raw.get("decisions", []), raw.get("runs", []), raw.get("merges", []), raw.get("deploys", [])
    )


__all__ = [
    "STAGES",
    "DecisionTimes",
    "DeployTimes",
    "MergeTimes",
    "OrderStages",
    "RunEvent",
    "RunTimes",
    "StageSummary",
    "human",
    "order_stages",
    "render",
    "rows_from_mapping",
    "summarize",
]
