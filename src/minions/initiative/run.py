"""One initiative run: capacity → signals → triage → grounding, tiers and
filing, for every project (crew-initiative §1-§5, #337).

``run_initiative`` is what ``minions cron initiative`` and the tenant
``initiative`` job call. It is dry-run unless told otherwise: a dry run still
asks the models (that is the point of looking), but files nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from minions.initiative.capacity import Capacity, initiative_enabled, kill_switch_on
from minions.initiative.collect import CollectContext, Collector, SweepSignals, collect_signals
from minions.initiative.filing import FilingResult, file_proposal
from minions.initiative.grounding import GroundingInputs
from minions.initiative.lane_gap import GROOMABLE, gap_signal
from minions.initiative.models import InitiativeItem, WorkProposal
from minions.initiative.outcomes import demoted
from minions.initiative.score import MIN_OUTCOMES, ScoreInputs
from minions.initiative.triage import Call, SpendCap, TriageContext, preview, triage
from minions.lanes.model import LaneSweep, lane_of_item, sweeps_from_reports

if TYPE_CHECKING:
    from minions.approval.store_factory import DecisionStoreLike
    from minions.initiative.store import InitiativeStoreLike
    from minions.lanes.store import LaneSweepStoreLike
    from minions.models.manifest import Manifest
    from minions.notify.base import Notifier

logger = logging.getLogger(__name__)


@dataclass
class ProjectRun:
    project: str
    ran: bool
    why_not: str = ""
    signals: int = 0
    filed: list[tuple[WorkProposal, FilingResult]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    spent_usd: float = 0.0
    updates: list[str] = field(default_factory=list)  # outcomes

    def lines(self) -> list[str]:
        updates = [f"  - {u}" for u in self.updates]
        if not self.ran:
            return [f"- **{self.project}**: skipped ({self.why_not})", *updates]
        out = [
            f"- **{self.project}**: {self.signals} signal(s), {len(self.filed)} proposal(s), "
            f"reserved ${self.spent_usd:.3f}"
        ]
        for p, r in self.filed:
            tier = r.item.tier if r.item is not None else "-"
            outcome = r.outcome or "not filed"
            out.append(f"  - [{outcome} · {tier}] {p.title} ({p.proposer_role}): {r.reason}")
        out += [f"  - _{n}_" for n in self.notes]
        return out + updates


@dataclass
class InitiativeReport:
    dry_run: bool
    asked: bool = True
    projects: list[ProjectRun] = field(default_factory=list)

    @property
    def spent_usd(self) -> float:
        return sum(p.spent_usd for p in self.projects)

    def to_markdown(self) -> str:
        head = "# Crew initiative"
        if not self.asked:
            head += " (preview: no model calls, nothing filed)"
        elif self.dry_run:
            head += " (dry run: nothing filed)"
        lines = [head, ""]
        for p in self.projects:
            lines += p.lines()
        if not self.projects:
            lines.append("- no active projects")
        lines += ["", f"Reserved spend: ${self.spent_usd:.3f}"]
        return "\n".join(lines)


def acceptance_rate(outcomes: list[InitiativeItem]) -> float | None:
    """Merged over decided, once there are enough outcomes to mean something."""
    decided = [i for i in outcomes if i.state in ("merged", "closed_by_owner", "reverted")]
    if len(decided) < MIN_OUTCOMES:
        return None
    return sum(1 for i in decided if i.state == "merged") / len(decided)


def has_checks(manifest: Manifest, repo_root: Any = None) -> bool:
    """The project has something to run its change against."""
    cfg = manifest.preflight
    if not cfg.enabled:
        return False
    if repo_root is None:
        return True  # the engineer's preflight autodetects from the clone
    from minions.preflight.autodetect import effective_config

    eff = effective_config(cfg, repo_root)
    return bool(eff.test or eff.lint or eff.typecheck or eff.build)


def roster_roles(manifest: Manifest) -> list[str]:
    from minions.agents.roster import project_role_slots

    return list(dict.fromkeys(r.value for r in project_role_slots(manifest)))


def _ref_state(gh: Any) -> Callable[[int], str | None] | None:
    if gh is None or not hasattr(gh, "get_issue"):
        return None
    from minions.github.client import GitHubError

    cache: dict[int, str | None] = {}

    def state(number: int) -> str | None:
        if number not in cache:
            try:
                issue = gh.get_issue(number)
                cache[number] = "open_issue" if issue.state == "open" else "closed_issue"
            except GitHubError as e:
                cache[number] = "missing" if getattr(e, "status_code", None) == 404 else None
            except Exception:  # noqa: BLE001 - unknown is never a reason to drop
                cache[number] = None
        return cache[number]

    return state


def _open_issues(gh: Any) -> list[tuple[int, str]]:
    if gh is None or not hasattr(gh, "list_open_issues"):
        return []
    try:
        return [(i.number, i.title) for i in gh.list_open_issues(per_page=100)]
    except Exception:  # noqa: BLE001
        return []


def _record_lane_sweeps(
    lane_store: LaneSweepStoreLike | None, ctx: CollectContext, sweep: SweepSignals
) -> set[str]:
    """Record what each lane's collectors found. Never fails the sweep.
    Returns the lanes a collector covered."""
    if lane_store is None:
        return set()
    try:
        reports = [(r.name, r.signals, r.skipped, r.error) for r in sweep.reports]
        sweeps = sweeps_from_reports(ctx.tenant_id, ctx.project, reports, ctx.now)
        lane_store.record(sweeps)
        return {s.lane for s in sweeps}
    except Exception:  # noqa: BLE001 - a record we couldn't write is not a failed sweep
        logger.warning(
            "initiative: could not record lane sweeps for %s", ctx.project, exc_info=True
        )
        return set()


def _record_groomer_sweeps(
    lane_store: LaneSweepStoreLike | None,
    ctx: CollectContext,
    gaps: list[str],
    covered: set[str],
    filed_by_lane: dict[str, int],
    *,
    grounded: bool,
) -> None:
    """The groomer's look at its lanes. A lane a collector also covers is only
    rewritten when the groomer found something, so a quiet groomer never
    overwrites a collector's finding."""
    if lane_store is None or not gaps:
        return
    try:
        out: list[LaneSweep] = []
        for lane in gaps:
            n = filed_by_lane.get(lane, 0)
            if lane in covered and not n:
                continue
            detail: str | None = None
            if not grounded:
                outcome = "skipped"
                detail = "nothing to ground a proposal in: no launch brief or repo files"
            else:
                outcome = "found" if n else "nothing_found"
            out.append(
                LaneSweep(
                    tenant_id=ctx.tenant_id,
                    project=ctx.project,
                    lane=lane,  # type: ignore[arg-type]
                    swept_at=ctx.now,
                    signals_found=n,
                    outcome=outcome,  # type: ignore[arg-type]
                    detail=detail,
                )
            )
        lane_store.record(out)
    except Exception:  # noqa: BLE001
        logger.warning(
            "initiative: could not record groomer sweeps for %s", ctx.project, exc_info=True
        )


def _recent_merged_titles(gh: Any, ctx: CollectContext) -> list[str]:
    if gh is None or not hasattr(gh, "list_merged_pull_requests"):
        return []
    try:
        from datetime import timedelta

        prs = gh.list_merged_pull_requests(
            base=ctx.branch, since=ctx.now - timedelta(days=30), until=ctx.now, limit=10
        )
        return [str(p["title"]) for p in prs]
    except Exception:  # noqa: BLE001 - context only
        return []


def run_project(
    ctx: CollectContext,
    *,
    capacity: Capacity,
    collectors: list[Collector],
    initiative_store: InitiativeStoreLike,
    decision_store: DecisionStoreLike,
    notifier: Notifier,
    call: Call | None,
    model_for: Callable[[str], str],
    charter: str | None = None,
    dry_run: bool = True,
    lane_store: LaneSweepStoreLike | None = None,
) -> ProjectRun:
    """``call=None`` previews: no model call, nothing filed."""
    m = ctx.manifest
    if not capacity.has_capacity:
        return ProjectRun(m.name, False, "; ".join(capacity.reasons) or "no capacity")

    sweep = collect_signals(ctx, collectors)
    covered = _record_lane_sweeps(lane_store, ctx, sweep)
    run = ProjectRun(m.name, True, signals=len(sweep.signals))
    # Lanes with room and nothing ready: the groomer may propose for them. This
    # reads counts only; a project with every lane full never reaches a model.
    # Only for projects onboarded into launch: existing projects keep today's behaviour.
    gaps = capacity.gap_lanes(GROOMABLE) if m.launch_eligible else []
    gap = gap_signal(ctx, gaps) if gaps else None
    if gap is not None:
        sweep.signals.append(gap)
    if not sweep.signals:
        if gaps:
            _record_groomer_sweeps(lane_store, ctx, gaps, covered, {}, grounded=False)
        run.notes.append("nothing to triage")
        return run

    gh = ctx.gh
    read_file = ctx.read_file if gh is not None else None
    open_issues = _open_issues(gh)
    outcomes = initiative_store.recent_outcomes(ctx.tenant_id, m.name, limit=20)
    roles = roster_roles(m)
    cap = SpendCap(limit_usd=m.initiative.max_usd_per_run, model_for=model_for)
    tctx = TriageContext(
        manifest=m,
        sweep=sweep,
        roles=roles,
        charter=charter,
        open_issues=open_issues,
        rejections=[i for i in outcomes if i.state in ("closed_by_owner", "reverted")],
        read_file=read_file,
        gap_lanes=gaps if gap is not None else [],
        recent_merged=_recent_merged_titles(gh, ctx) if gap is not None else [],
    )
    if call is None:
        run.notes += preview(tctx, cap)
        return run
    result = triage(tctx, call=call, cap=cap)
    run.spent_usd = result.spent_usd
    run.notes += result.notes

    files: set[str] | None = None
    if gh is not None:
        try:
            files = set(ctx.files())
        except Exception:  # noqa: BLE001 - unknown, never a violation
            files = None
    from minions.crews.plan_grounding import PlanFacts

    grounding = GroundingInputs(
        sweep=sweep,
        files=files,
        read_file=read_file,
        ref_state=_ref_state(gh),
        roles=set(roles),
        facts=PlanFacts(read_file=read_file) if read_file is not None else None,
    )
    score_inputs = ScoreInputs(
        acceptance_rate=acceptance_rate(outcomes),
        has_preflight=has_checks(m, ctx.repo_root),
        has_charter=None,  # this codebase has no charters yet
        demoted=demoted(outcomes, ctx.now),
    )
    # One slot per free in-flight place; at least one, since capacity said yes.
    slots = max(1, capacity.inputs.max_in_flight - capacity.inputs.in_flight)
    filed = 0
    lanes_started: set[str] = set()
    filed_by_lane: dict[str, int] = {}
    for p in sorted(result.proposals, key=lambda p: -p.confidence):
        if filed >= slots:
            run.notes.append(f"'{p.title}' left for the next run: no free slot")
            continue
        source = p.source or next(
            (s.source for s in sweep.signals if any(e.id in p.evidence_ids for e in s.evidence)),
            "",
        )
        lane = lane_of_item(p.kind, source or None)
        if not capacity.lane_has_room(lane) or lane in lanes_started:
            run.notes.append(f"'{p.title}' waits: the {lane} lane already has an item in flight")
            continue
        r = file_proposal(
            p,
            manifest=m,
            tenant_id=ctx.tenant_id,
            grounding=grounding,
            score_inputs=score_inputs,
            initiative_store=initiative_store,
            decision_store=decision_store,
            notifier=notifier,
            now=ctx.now,
            dry_run=dry_run,
        )
        run.filed.append((p, r))
        if r.outcome in ("started", "proposed"):
            filed += 1
            lanes_started.add(lane)
            filed_by_lane[lane] = filed_by_lane.get(lane, 0) + 1
    if gaps:
        _record_groomer_sweeps(
            lane_store, ctx, gaps, covered, filed_by_lane, grounded=gap is not None
        )
    return run


def run_initiative(
    manifests: list[Manifest],
    *,
    tenant_for: Callable[[Manifest], str | None],
    capacity_for: Callable[[Manifest], Capacity],
    context_for: Callable[[Manifest, str], CollectContext],
    model_for: Callable[[Manifest], Callable[[str], str]],
    call_for: Callable[[Manifest, str], Call] | None,
    collectors: list[Collector],
    initiative_store: InitiativeStoreLike,
    decision_store: DecisionStoreLike,
    notifier: Notifier,
    track: Callable[[Manifest, str, datetime], list[str]] | None = None,
    dry_run: bool = True,
    now: datetime | None = None,
    lane_store: LaneSweepStoreLike | None = None,
) -> InitiativeReport:
    """Every project, one at a time. One project failing never stops the rest.

    ``call_for=None`` previews: signals and worst-case cost, no model call.
    """
    report = InitiativeReport(dry_run=dry_run or call_for is None, asked=call_for is not None)
    now = now or datetime.now(UTC)
    for m in manifests:
        updates: list[str] = []
        tenant = tenant_for(m)
        # What came of earlier work is recorded first: it frees slots, and a
        # decline or a revert counts even where initiative is now off.
        if track is not None and tenant is not None:
            try:
                updates = track(m, tenant, now)
            except Exception as e:  # noqa: BLE001
                logger.exception("initiative: tracking %s failed", m.name)
                updates = [f"tracking outcomes failed: {type(e).__name__}: {e}"]
        run = _run_one(
            m,
            tenant,
            capacity_for=capacity_for,
            context_for=context_for,
            model_for=model_for,
            call_for=call_for,
            collectors=collectors,
            initiative_store=initiative_store,
            decision_store=decision_store,
            notifier=notifier,
            dry_run=dry_run,
            now=now,
            lane_store=lane_store,
        )
        run.updates = updates
        report.projects.append(run)
    return report


def _run_one(
    m: Manifest,
    tenant: str | None,
    *,
    capacity_for: Callable[[Manifest], Capacity],
    context_for: Callable[[Manifest, str], CollectContext],
    model_for: Callable[[Manifest], Callable[[str], str]],
    call_for: Callable[[Manifest, str], Call] | None,
    collectors: list[Collector],
    initiative_store: InitiativeStoreLike,
    decision_store: DecisionStoreLike,
    notifier: Notifier,
    dry_run: bool,
    now: datetime,
    lane_store: LaneSweepStoreLike | None = None,
) -> ProjectRun:
    if kill_switch_on():
        return ProjectRun(m.name, False, "MINIONS_INITIATIVE is off")
    if not initiative_enabled(m):
        return ProjectRun(m.name, False, "initiative is off for this project")
    if tenant is None:
        return ProjectRun(m.name, False, "no tenant to file under")
    try:
        capacity = capacity_for(m)
        if not capacity.has_capacity:
            return ProjectRun(m.name, False, "; ".join(capacity.reasons) or "no capacity")
        ctx = context_for(m, tenant)
        ctx.now = now
        return run_project(
            ctx,
            capacity=capacity,
            collectors=collectors,
            initiative_store=initiative_store,
            decision_store=decision_store,
            notifier=notifier,
            call=call_for(m, tenant) if call_for is not None else None,
            model_for=model_for(m),
            dry_run=dry_run or call_for is None,
            lane_store=lane_store,
        )
    except Exception as e:  # noqa: BLE001
        logger.exception("initiative: %s failed", m.name)
        return ProjectRun(m.name, False, f"failed: {type(e).__name__}: {e}")
