"""Launch report: what a project's first sprints cost and produced.

Pure aggregation over plain rows (always-busy-crew task 2, design section 7).
Every figure carries its source, and spend that cannot be tied to a sprint,
lane or decision is reported as ``unattributed``, never guessed.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from minions.lanes.model import lane_of_item

LAUNCH_SPRINTS = 3
UNATTRIBUTED = "unattributed"
OUTSIDE_SPRINT = "outside_sprint"
JOB_EVENTS = ("job_succeeded", "job_retrying", "job_dead")

Row = Mapping[str, Any]


def sprint_index(decisions: Iterable[Row]) -> dict[str, int]:
    """Map decision id -> launch sprint number (1..) per project.

    Sprints are the distinct ``sprint_number`` values among non-rejected
    decisions of a project, ranked in order; the first three are the launch.
    """
    per_project: dict[str, set[int]] = defaultdict(set)
    for d in decisions:
        if d.get("sprint_number") is not None and d.get("status") != "rejected":
            per_project[str(d["project"])].add(int(d["sprint_number"]))
    rank = {p: {n: i + 1 for i, n in enumerate(sorted(ns))} for p, ns in per_project.items()}
    out: dict[str, int] = {}
    for d in decisions:
        n = d.get("sprint_number")
        if n is not None and int(n) in rank.get(str(d["project"]), {}):
            out[str(d["id"])] = rank[str(d["project"])][int(n)]
    return out


def _label(sprint: int | None) -> str:
    if sprint is None:
        return OUTSIDE_SPRINT
    return f"sprint_{sprint}" if sprint <= LAUNCH_SPRINTS else "after_launch"


@dataclass
class ProjectReport:
    project: str
    spend_total: float = 0.0
    spend_by_sprint: dict[str, float] = field(default_factory=dict)
    spend_by_lane: dict[str, float] = field(default_factory=dict)
    spend_by_role: dict[str, float] = field(default_factory=dict)
    unattributed_usd: float = 0.0
    unattributed_rows: int = 0
    cost_rows: int = 0
    prs_opened: int = 0
    prs_merged: int = 0
    cost_per_pr: float | None = None
    retries: dict[str, int] = field(default_factory=dict)
    jobs: dict[str, Any] = field(default_factory=dict)
    initiative: dict[str, int] = field(default_factory=dict)


def _num(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def build_report(
    *,
    decisions: list[Row],
    costs: list[Row],
    runs: list[Row],
    job_events: list[Row],
    items: list[Row],
) -> list[ProjectReport]:
    """One ProjectReport per project seen in any input, sorted by name."""
    sprints = sprint_index(decisions)
    decision_sprint = {str(d["id"]): sprints.get(str(d["id"])) for d in decisions}
    lane_of: dict[str, str] = {}
    for it in items:
        if it.get("decision_id"):
            lane_of[str(it["decision_id"])] = lane_of_item(str(it.get("kind")), it.get("source"))

    projects: dict[str, ProjectReport] = {}

    def rep(name: Any) -> ProjectReport:
        key = str(name or "")
        return projects.setdefault(key, ProjectReport(project=key))

    def bump(d: dict[str, float], k: str, v: float) -> None:
        d[k] = round(d.get(k, 0.0) + v, 6)

    for c in costs:
        r = rep(c.get("project"))
        usd = float(c.get("cost_usd") or 0.0)
        r.cost_rows += 1
        r.spend_total = round(r.spend_total + usd, 6)
        bump(r.spend_by_role, str(c.get("role") or UNATTRIBUTED), usd)
        did = str(c.get("decision_id") or "")
        if not did or did not in decision_sprint:
            r.unattributed_usd = round(r.unattributed_usd + usd, 6)
            r.unattributed_rows += 1
            bump(r.spend_by_sprint, UNATTRIBUTED, usd)
            bump(r.spend_by_lane, UNATTRIBUTED, usd)
            continue
        bump(r.spend_by_sprint, _label(decision_sprint[did]), usd)
        bump(r.spend_by_lane, lane_of.get(did, UNATTRIBUTED), usd)

    pr_urls: dict[str, set[str]] = defaultdict(set)
    merged: dict[str, set[str]] = defaultdict(set)
    for run in runs:
        r = rep(run.get("project"))
        payload = run.get("payload") or {}
        url = run.get("pr_url") or payload.get("pr_url")
        if url:
            pr_urls[r.project].add(str(url))
            if payload.get("merged_at") or payload.get("review_status") == "merged":
                merged[r.project].add(str(url))
        for key in ("followup_attempts", "iteration_count", "review_round"):
            r.retries[key] = r.retries.get(key, 0) + _num(payload.get(key))
    for name, r in projects.items():
        r.prs_opened = len(pr_urls[name])
        r.prs_merged = len(merged[name])
        if r.prs_opened:
            # Only spend tied to a decision can be divided over PRs honestly.
            attributed = r.spend_total - r.unattributed_usd
            r.cost_per_pr = round(attributed / r.prs_opened, 4)

    for ev in job_events:
        r = rep(ev.get("project"))
        p = ev.get("payload") or {}
        j = r.jobs
        j["events"] = j.get("events", 0) + 1
        j[ev["event"]] = j.get(ev["event"], 0) + 1
        secs = p.get("duration_seconds")
        if isinstance(secs, int | float):
            j["measured"] = j.get("measured", 0) + 1
            j["worker_seconds"] = round(j.get("worker_seconds", 0.0) + float(secs), 3)
            run_id = p.get("actions_run_id")
            if run_id:
                j.setdefault("actions_runs", set()).add(str(run_id))
    for r in projects.values():
        if "actions_runs" in r.jobs:
            r.jobs["actions_runs"] = len(r.jobs["actions_runs"])

    for it in items:
        r = rep(it.get("project"))
        st = str(it.get("state") or "unknown")
        r.initiative[st] = r.initiative.get(st, 0) + 1

    return [projects[k] for k in sorted(projects)]


def actions_billable_minutes(started_at_epoch: float, ended_at_epoch: float) -> int:
    """GitHub bills each job run rounded up to a whole minute."""
    return max(1, math.ceil(max(ended_at_epoch - started_at_epoch, 0.0) / 60.0))


def render_text(reports: list[ProjectReport]) -> str:
    lines: list[str] = []
    for r in reports:
        lines.append(f"== {r.project or '(no project)'}")
        lines.append(
            f"spend ${r.spend_total:.2f} over {r.cost_rows} cost rows "
            f"(source: cost_log); unattributed ${r.unattributed_usd:.2f} "
            f"in {r.unattributed_rows} rows with no decision"
        )
        for title, d in (
            ("by sprint", r.spend_by_sprint),
            ("by lane", r.spend_by_lane),
            ("by role", r.spend_by_role),
        ):
            body = ", ".join(f"{k} ${v:.2f}" for k, v in sorted(d.items(), key=lambda kv: -kv[1]))
            lines.append(f"  {title}: {body or 'none'}")
        cpp = f"${r.cost_per_pr:.2f}" if r.cost_per_pr is not None else "n/a (no PRs)"
        lines.append(
            f"  PRs opened {r.prs_opened}, merged {r.prs_merged}, "
            f"cost per PR {cpp} (source: engineer_runs)"
        )
        lines.append(f"  retries: {r.retries or 'none recorded'}")
        j = r.jobs
        if j:
            lines.append(
                f"  worker jobs {j.get('events', 0)}, timed {j.get('measured', 0)}, "
                f"worker seconds {j.get('worker_seconds', 0)}, "
                f"Actions runs {j.get('actions_runs', 0)} (source: job activity events)"
            )
        else:
            lines.append("  worker jobs: none recorded")
        lines.append(f"  initiative items: {r.initiative or 'none'}")
        lines.append("  autonomy and stage: not available yet (tasks 3 and 4)")
    return "\n".join(lines) if lines else "no launch data"
