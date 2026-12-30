"""Tenant job scheduler: the one producer of recurring jobs (epic #212, WS2).

Contract: ``openspec/changes/tenant-control-plane/design.md`` C3 and C4.

``materialize_jobs`` runs at the start of every ``minions worker --once``.
For each tenant project and ritual kind it keeps exactly one active job,
the *next* occurrence, with its ``run_at`` in the future until it is due.
That row is also what HQ reads as the next run time. The worker never
enqueues follow-ups (A3).

    planning run_at = max(base + cadence, last proposal resolution + cadence, now)
    scrum    run_at = max(base + cadence, now)
    base            = last finished job of that kind, else the project's creation

* **Missed periods coalesce** (A10): a worker outage yields one due job,
  not one per missed interval.
* **No planning while a sprint proposal is pending** (A11), **or while an
  approved sprint is still in flight** (#229): its execution or its PR isn't
  finished, and planning again would re-propose the same work.
* **First planning follows analysis** (#541), not the dossier PR decision.
  An active initial analysis gates planning. Once it ends, the crew can draft
  from a verified dossier or use the existing repo-profile fallback on failure.
* **Jobs this scheduler did not create are left alone.** Onboarding's
  run-now jobs share the ritual dedupe key, so the scheduler sees them as
  the active occurrence and adds nothing (A12). Only ``source=scheduler``
  jobs are rescheduled when a cadence changes.
* **Tenant-wide safety nets** (A13): an hourly ``execute_approved`` sweep
  while approved decisions wait, and an hourly ``pr_sync`` while engineer
  runs have unmerged PRs. They take over from the #205 hourly backstop.

``materialize_jobs`` does no I/O beyond the job store. ``load_scheduler_inputs``
reads everything else in one unscoped pass.

* **One cadence resolver** (clean-sprint-unblock D-B): the planning
  cadence a project is scheduled with is resolved by
  ``sprints/window.py:effective_cadence_hours`` — saved HQ settings,
  else the manifest, else 168 — the same value the sprint window uses,
  so recurrence and the window can never disagree.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from minions.jobs.models import (
    DEFAULT_MAX_ATTEMPTS,
    Job,
    JobKind,
    JobStatus,
    dossier_analysis_key,
    execute_sweep_key,
    initiative_key,
    pr_review_key,
    pr_sync_key,
    progress_summary_key,
    proposal_check_key,
    ritual_key,
    site_sentry_key,
    sprint_close_key,
)
from minions.jobs.store import JobStore
from minions.launch.mode import LaunchSettings, settings_for
from minions.launch.onboard import (
    MISSING_BRIEF_CHECKED_REASON,
    MISSING_BRIEF_REASON,
    has_saved_brief,
)
from minions.lessons.producer import PRODUCE_FOR
from minions.models.manifest import Manifest
from minions.settings.model import CADENCE_MIN_HOURS
from minions.sprint_delivery.policy import reliable_sprint_delivery_enabled
from minions.sprints.window import effective_cadence_hours
from minions.startup.authorize import StartupFacts
from minions.startup.gate import scheduling_hold

logger = logging.getLogger(__name__)

SAFETY_NET_INTERVAL = timedelta(hours=1)
# Tenant Site Sentry (#262, D3): probe a monitored site every 10 minutes;
# look for a deployment to monitor every 6 hours until one is found.
SENTRY_PROBE_INTERVAL = timedelta(minutes=10)
SENTRY_DISCOVER_INTERVAL = timedelta(hours=6)
INITIATIVE_INTERVAL = timedelta(hours=24)
# #389: how often a tenant's pending sprint proposals are re-checked.
PROPOSAL_CHECK_INTERVAL = timedelta(hours=6)
PROGRESS_SUMMARY_INTERVAL = timedelta(hours=6)
# A new project's owner is still choosing its settings; their own finish
# queues the analysis. The backstop waits this long (onboarding-v2 task 5).
DOSSIER_BACKSTOP_GRACE = timedelta(hours=1)
#: A sprint still without a terminal close receipt gets its grace visit
#: again this long after the last one finished (a failed stage, e.g. an
#: audit the database refused, is retried instead of left open forever).
CLOSE_RETRY_AFTER = timedelta(hours=1)
#: PR-D3 (d): the grace retry is BOUNDED — after this many finished
#: grace visits a still-open sprint is no longer re-offered; the close
#: pass lands its explicit unverified exit (MAX_CLOSE_ATTEMPTS) and the
#: owner's release answer is its scoped machinery recovery.
CLOSE_GRACE_MAX_FINISHES = 6
#: PR-D3 (b): a terminally closed sprint gets a fulfillment-sync grace
#: visit at most this often — late merges are credited to the original
#: decision without re-running its close chain.
FULFILLMENT_SYNC_AFTER = timedelta(hours=24)
#: company-knowledge K-4: a closed sprint whose retro is still pending gets
#: a grace visit this long after its last one (the retro bounds its own
#: retries and then reads unverified), and a written retro gets a daily
#: visit for this long after it was written, so late merges and a late
#: owner answer reach it as addenda. Only cohort projects have retros.
RETRO_RETRY_AFTER = timedelta(hours=1)
RETRO_ADDENDA_FOR = timedelta(days=14)
#: A closed cohort sprint with no retro row at all (the store was down at
#: close) gets at most this many grace visits to write one.
RETRO_MISSING_MAX = 6
#: K-5 (#815 r2, Dot): a written retro whose lessons are not all recorded and
#: bound is owed a daily visit for this long after it was written, past the
#: addenda window too. After it, the unproduced lessons are never presented
#: (the producer is the only way in) and the retro owes nothing more.
LESSONS_PRODUCE_FOR = PRODUCE_FOR  # one window, the producer's own (#815 r3)
SCHEDULER_SOURCE = "scheduler"
DEFAULT_CADENCE_HOURS = 168
# Planning is work, not a ritual: its recurrence follows the manifest
# cadence down to the canonical 1h minimum from the settings model.
MIN_PLANNING_CADENCE_HOURS = CADENCE_MIN_HOURS
# Scrum is a ritual: it runs at most once a day, whatever a manifest says.
MIN_RITUAL_CADENCE_HOURS = 24


@dataclass(frozen=True)
class SprintCloseDue:
    """One due close-pass visit for one sprint (clean-sprint-unblock D-D1):
    materialized from the sprint's frozen window (or the window derived
    from its approval time + the resolved cadence, until the close job
    persists the freeze). ``visit`` is midpoint / end / grace."""

    tenant_id: UUID
    project: str
    decision_id: str
    visit: str
    run_at: datetime


@dataclass(frozen=True)
class ProjectInput:
    """What the scheduler needs to know about one tenant project."""

    tenant_id: UUID
    project: str
    created_at: datetime
    planning_cadence_hours: int = DEFAULT_CADENCE_HOURS
    scrum_cadence_hours: int = DEFAULT_CADENCE_HOURS
    # Highest sprint number among the project's pending sprint proposals.
    pending_proposal_sprint: int | None = None
    # When the latest non-pending sprint proposal was approved or rejected.
    last_proposal_resolved_at: datetime | None = None
    # Highest sprint number that is approved and still in flight: not yet
    # executed, or executed with its PR still open (#229).
    in_flight_sprint: int | None = None
    # Site Sentry (#262): the project's GitHub repo, and its production URL
    # when one came from the repo's own deployments. No repo, no Sentry job.
    sentry_repo: str | None = None
    sentry_url: str | None = None
    # Crew initiative (#337) runs only where the tenant's manifest says
    # ``initiative: {enabled: true}`` in so many words: the manifest default
    # is on, but turning it on for a workspace is the owner's call.
    initiative_opt_in: bool = False
    # Launch mode (always-busy-crew task 6). ``launch_counted`` is the number
    # of approved or executed sprints when this project could be in launch
    # (eligible, owner has not turned it off, MINIONS_LAUNCH=on); None when it
    # cannot. ``launch_unexecuted_sprint`` is the highest sprint approved but
    # not yet executed.
    launch_counted: int | None = None
    launch_extended: bool = False
    launch_unexecuted_sprint: int | None = None
    # project-direction A2: the newest crew merge, and the newest merge the
    # project's "what changed" summary already covers.
    newest_merge_at: datetime | None = None
    summary_through_at: datetime | None = None
    # dossier-at-onboarding D1: False when the project has no dossier draft
    # in any state. Defaults to True so a project is never analysed by accident.
    has_dossier: bool = True
    # #533: the project has proposed a sprint at least once (pending or
    # resolved). False means the next planning run is the first one, which
    # is the one the dossier decision gates.
    ever_proposed: bool = False
    launch_brief_ready: bool = False
    # Dedicated close pass (D-D1): this project's due close visits.
    close_due: tuple[SprintCloseDue, ...] = ()
    # Planning gate release (PR-C, D-C1): the in-flight predecessor has
    # a COMMITTED, LINKED terminal receipt (floor + audit + lead), or
    # the owner released planning over its unverified close. Read by
    # load_scheduler_inputs from stored records only; both default
    # False, which is exactly the pre-PR-C behavior.
    prior_close_verified: bool = False
    prior_owner_released: bool = False
    prior_owner_answer_not_released: bool = False
    # beta-startup-lifecycle S-2: the project's startup facts. None means the
    # caller did not read them (callers that predate the gate), which keeps
    # today's behaviour; the production loader always fills them, and a
    # legacy project's facts answer Legacy, which also keeps today's behaviour.
    startup: StartupFacts | None = None


@dataclass(frozen=True)
class TenantInput:
    tenant_id: UUID
    approved_unexecuted: int = 0
    unmerged_runs: int = 0
    # Crew merges from the last day whose post-merge CI check has not been recorded.
    postmerge_pending: int = 0
    # dossier-at-onboarding D5: dossier asks the PR review sweep still has to
    # act on (waiting, approved, or declined with the PR not yet closed).
    dossier_waiting: int = 0
    # company-knowledge K-2 task 2: the tenant's projects in the knowledge
    # cohort. Non-zero adds the refresh-only catch-up visit below.
    knowledge_projects: int = 0


@dataclass
class SchedulerInputs:
    projects: list[ProjectInput] = field(default_factory=list)
    tenants: list[TenantInput] = field(default_factory=list)


Action = Literal["enqueued", "rescheduled", "kept", "blocked"]


class MaterializeOutcome(BaseModel):
    tenant_id: UUID
    project: str | None
    kind: JobKind
    action: Action
    run_at: datetime | None = None
    reason: str | None = None


class MaterializeReport(BaseModel):
    outcomes: list[MaterializeOutcome] = []

    def count(self, action: Action) -> int:
        return sum(1 for o in self.outcomes if o.action == action)


# #328: a pending sprint proposal blocks planning whether or not its
# sprint_number column is set: the board reads the payload's number first,
# and an unnumbered proposal is still one the owner hasn't decided. The
# number reported is 0 when neither the column nor the payload has one.
PENDING_PROPOSAL_SQL = """
    status = 'pending'
    AND (sprint_number IS NOT NULL
         OR payload->>'sprint_number' IS NOT NULL
         OR structured_plan IS NOT NULL)
    AND COALESCE(payload->>'summary', '') NOT LIKE '%%[DRY RUN]%%'
"""
PENDING_SPRINT_NUMBER_SQL = "COALESCE(sprint_number, NULLIF(payload->>'sprint_number', '')::int, 0)"

# #533: what makes a decision a sprint proposal, for "has this project ever
# proposed" — the pending definition (A11/#328) without the status filter,
# so a resolved proposal counts too. Dossier asks carry none of these.
EVER_PROPOSED_SQL = """
    (sprint_number IS NOT NULL
     OR payload->>'sprint_number' IS NOT NULL
     OR structured_plan IS NOT NULL)
    AND COALESCE(payload->>'summary', '') NOT LIKE '%%[DRY RUN]%%'
"""

ANALYSIS_WAITING_REASON = "waiting for the initial repo analysis to finish"
STARTUP_HOLD_PREFIX = "startup: "
_FIRST_PLAN_EVIDENCE_RECHECK = "first_plan_evidence_recheck"
_FIRST_PLAN_BRIEF_RECHECK = "first_plan_brief_recheck"
_OLD_DOSSIER_SKIP = "skipped: waiting on your decision on the project dossier"


def describe_pending(sprint: int) -> str:
    return f"Sprint {sprint}" if sprint else "a sprint proposal"


# ---- pure scheduling --------------------------------------------------------


def launch_settings(p: ProjectInput) -> LaunchSettings | None:
    """The project's launch settings, or None when it is not in launch."""
    if p.launch_counted is None:
        return None
    return settings_for(p.launch_counted, extended=p.launch_extended)


def _initiative_interval(p: ProjectInput) -> timedelta:
    s = launch_settings(p)
    return timedelta(hours=s.initiative_hours) if s is not None else INITIATIVE_INTERVAL


def effective_cadence(p: ProjectInput) -> tuple[int, int]:
    """(planning, scrum) cadence in hours. Computed, never written back.

    In launch, the launch planning gap applies unless the resolved
    cadence (the owner's saved HQ cadence, else the manifest's) is
    shorter: an owner who set a shorter cadence gets it (D-B2 as amended
    Dec 27). With no cadence set the resolver gives 168, so the launch
    gap stands exactly as before."""
    s = launch_settings(p)
    if s is None:
        return p.planning_cadence_hours, p.scrum_cadence_hours
    return min(s.planning_gap_hours, p.planning_cadence_hours), s.scrum_hours


def planning_blocker(p: ProjectInput) -> str | None:
    """Why the project must not plan now, or None.

    The in-flight branch delegates to the ONE shared predicate
    (``sprint_audit/gate_release.may_plan_next``, PR-C): a committed
    terminal receipt — or the owner's release over an unverified
    close — releases planning even while an old PR is still open;
    without one, the pre-existing in-flight block stands verbatim."""
    if p.pending_proposal_sprint is not None:
        return f"waiting on approval of {describe_pending(p.pending_proposal_sprint)}"
    if launch_settings(p) is not None:
        # In launch, planning does not wait for every PR to merge: only for an
        # approved sprint the engineer has not picked up yet.
        if p.launch_unexecuted_sprint is not None:
            return f"waiting on Sprint {p.launch_unexecuted_sprint} to start (approved, not run)"
        return None
    if p.in_flight_sprint is not None:
        from minions.sprint_audit.gate_release import PlanningFacts, may_plan_next

        # planning_blocker is pure over ProjectInput's fields: the
        # loader already resolved the receipt linkage from stored
        # records into prior_close_verified / prior_owner_released.
        verdict = may_plan_next(
            PlanningFacts(
                tenant_id=str(p.tenant_id),
                project=p.project,
                predecessor_sprint=p.in_flight_sprint,
                in_flight=True,
                verified_release=p.prior_close_verified,
                owner_released=p.prior_owner_released,
                owner_answer_not_released=p.prior_owner_answer_not_released,
            )
        )
        if verdict.allowed:
            return None
        if p.prior_owner_answer_not_released:
            return verdict.reason
        return f"waiting on Sprint {p.in_flight_sprint} to finish (in flight)"
    return None


def _is_ours(job: Job) -> bool:
    return job.payload.get("source") == SCHEDULER_SOURCE


#: The refresh-only flag on a ``proposal_check`` visit (company-knowledge K-2).
KNOWLEDGE_REFRESH: dict[str, bool] = {"knowledge_refresh": True}


def _flag_knowledge_refresh(store: JobStore, tenant_id: UUID, now: datetime) -> None:
    """Add the refresh flag to our own untouched pending visit that lacks it
    (one queued before the tenant joined the cohort). Its time is kept."""
    active = store.next_due(tenant_id, JobKind.PROPOSAL_CHECK, None)
    if (
        active is not None
        and _is_ours(active)
        and active.status == JobStatus.PENDING
        and not active.payload.get("knowledge_refresh")
    ):
        store.reschedule_untouched(active, active.run_at, payload_updates=dict(KNOWLEDGE_REFRESH))


def finished_initial_analysis(store: JobStore, tenant_id: UUID, project: str) -> Job | None:
    job = store.last_finished(tenant_id, JobKind.DOSSIER_ANALYSIS, project)
    if job is None or (job.outcome or "").startswith("dossier analysis dry_run:"):
        return None
    return job


def _ritual_due(
    store: JobStore, p: ProjectInput, kind: JobKind, cadence: timedelta
) -> tuple[datetime, dict[str, bool] | None]:
    """When the next occurrence is due, plus any atomic queue payload stamp."""
    last = store.last_finished(p.tenant_id, kind, p.project)
    due = (last.run_at if last is not None else p.created_at) + cadence
    if kind == JobKind.WEEKLY_PLANNING and p.last_proposal_resolved_at is not None:
        due = max(due, p.last_proposal_resolved_at + cadence)
    if kind == JobKind.WEEKLY_PLANNING and not p.ever_proposed:
        if (
            last is not None
            and last.status == JobStatus.SUCCEEDED
            and reliable_sprint_delivery_enabled(p.tenant_id)
        ):
            legacy_skip = last.outcome == f"skipped: {MISSING_BRIEF_REASON}"
            checked_skip = last.outcome == f"skipped: {MISSING_BRIEF_CHECKED_REASON}"
            if p.launch_brief_ready and (legacy_skip or checked_skip):
                if not last.payload.get(_FIRST_PLAN_BRIEF_RECHECK):
                    # The scheduler can see a saved brief that a stale worker
                    # cannot. Persist this separate retry allowance on its job,
                    # even if the earlier repository evidence retry was used.
                    return last.finished_at or last.run_at, {
                        _FIRST_PLAN_BRIEF_RECHECK: True,
                        _FIRST_PLAN_EVIDENCE_RECHECK: True,
                    }
                # A worker repeated the missing-brief result after the retry.
                # Fall back to the ordinary cadence instead of looping.
                return due, None
            if legacy_skip and not last.payload.get(_FIRST_PLAN_EVIDENCE_RECHECK):
                # Stamp the actual queue row, so a mixed-version worker that
                # repeats the old outcome cannot cause a fast retry loop.
                return last.finished_at or last.run_at, {_FIRST_PLAN_EVIDENCE_RECHECK: True}
        analysis = finished_initial_analysis(store, p.tenant_id, p.project)
        if analysis is not None:
            ready_at = analysis.finished_at or analysis.run_at
            # A real planning pass (even one which produced no proposal) uses
            # the ordinary cadence. A pass skipped by #540 did no planning.
            if (
                last is None
                or last.outcome == _OLD_DOSSIER_SKIP
                or (last.finished_at or last.run_at) < ready_at
            ):
                return ready_at, None
    return due, None


def _ensure(
    store: JobStore,
    report: MaterializeReport,
    *,
    tenant_id: UUID,
    project: str | None,
    kind: JobKind,
    dedupe_key: str,
    due: datetime,
    now: datetime,
    max_attempts: int | None = None,
    payload_updates: dict[str, bool] | None = None,
) -> None:
    """Keep exactly one active job for ``dedupe_key``, due at ``due`` (or now)."""
    active = store.next_due(tenant_id, kind, project)
    if kind == JobKind.EXECUTE_APPROVED and active is not None:
        # Any active execute job (an approval's or the sweep) covers the tenant.
        report.outcomes.append(
            MaterializeOutcome(
                tenant_id=tenant_id,
                project=project,
                kind=kind,
                action="kept",
                run_at=active.run_at,
            )
        )
        return
    run_at = max(due, now)
    if active is not None:
        # Reconcile only our own future job: a due one is about to run, and a
        # job the web inserted (onboarding, approval) is deliberately "now".
        if (
            _is_ours(active)
            and active.status == JobStatus.PENDING
            and active.run_at > now
            and active.run_at != run_at
            and store.reschedule_untouched(active, run_at, payload_updates=payload_updates)
        ):
            report.outcomes.append(
                MaterializeOutcome(
                    tenant_id=tenant_id,
                    project=project,
                    kind=kind,
                    action="rescheduled",
                    run_at=run_at,
                )
            )
            return
        report.outcomes.append(
            MaterializeOutcome(
                tenant_id=tenant_id,
                project=project,
                kind=kind,
                action="kept",
                run_at=active.run_at,
            )
        )
        return
    job = store.enqueue(
        Job(
            tenant_id=tenant_id,
            project=project,
            kind=kind,
            run_at=run_at,
            dedupe_key=dedupe_key,
            payload={"source": SCHEDULER_SOURCE, **(payload_updates or {})},
            created_at=now,
            max_attempts=max_attempts if max_attempts is not None else DEFAULT_MAX_ATTEMPTS,
        )
    )
    report.outcomes.append(
        MaterializeOutcome(
            tenant_id=tenant_id,
            project=project,
            kind=kind,
            action="enqueued",
            run_at=job.run_at,
        )
    )


def materialize_jobs(store: JobStore, inputs: SchedulerInputs, now: datetime) -> MaterializeReport:
    """Make the queue hold exactly the next occurrence of every recurring job.

    Idempotent: calling it again at the same ``now`` changes nothing.
    """
    report = MaterializeReport()

    for p in inputs.projects:
        blocker = planning_blocker(p)
        if (
            blocker is None
            and not p.ever_proposed
            and store.next_due(p.tenant_id, JobKind.DOSSIER_ANALYSIS, p.project) is not None
            and finished_initial_analysis(store, p.tenant_id, p.project) is None
        ):
            blocker = ANALYSIS_WAITING_REASON
        if blocker is None:
            held = scheduling_hold("weekly_planning", p.startup)
            if held is not None:
                blocker = STARTUP_HOLD_PREFIX + held
        if blocker is not None:
            report.outcomes.append(
                MaterializeOutcome(
                    tenant_id=p.tenant_id,
                    project=p.project,
                    kind=JobKind.WEEKLY_PLANNING,
                    action="blocked",
                    reason=blocker,
                )
            )
        else:
            cadence = timedelta(hours=effective_cadence(p)[0])
            due, stamp = _ritual_due(store, p, JobKind.WEEKLY_PLANNING, cadence)
            _ensure(
                store,
                report,
                tenant_id=p.tenant_id,
                project=p.project,
                kind=JobKind.WEEKLY_PLANNING,
                dedupe_key=ritual_key(p.tenant_id, p.project, JobKind.WEEKLY_PLANNING),
                due=due,
                now=now,
                payload_updates=stamp,
            )

        held = scheduling_hold("scrum", p.startup)
        if held is not None:
            # A deferred ritual does not advance its recurrence: nothing is
            # enqueued and nothing finishes.
            report.outcomes.append(
                MaterializeOutcome(
                    tenant_id=p.tenant_id,
                    project=p.project,
                    kind=JobKind.SCRUM,
                    action="blocked",
                    reason=STARTUP_HOLD_PREFIX + held,
                )
            )
            continue
        cadence = timedelta(hours=effective_cadence(p)[1])
        due, _ = _ritual_due(store, p, JobKind.SCRUM, cadence)
        _ensure(
            store,
            report,
            tenant_id=p.tenant_id,
            project=p.project,
            kind=JobKind.SCRUM,
            dedupe_key=ritual_key(p.tenant_id, p.project, JobKind.SCRUM),
            due=due,
            now=now,
        )

    for p in inputs.projects:
        if p.sentry_repo is None:
            continue
        if scheduling_hold("safety_observation", p.startup) is not None:
            continue
        # One job per project. With a URL it probes every 10 min; without one
        # it looks for a deployment every 6 h (review of #263: a project that
        # deployed before the webhook could fire still gets found). The first
        # run is due at once, and finding a URL pulls the next run forward.
        last = store.last_finished(p.tenant_id, JobKind.SITE_SENTRY, p.project)
        interval = SENTRY_PROBE_INTERVAL if p.sentry_url else SENTRY_DISCOVER_INTERVAL
        _ensure(
            store,
            report,
            tenant_id=p.tenant_id,
            project=p.project,
            kind=JobKind.SITE_SENTRY,
            dedupe_key=site_sentry_key(p.tenant_id, p.project),
            due=(last.run_at + interval) if last else now,
            now=now,
            # A failed probe is a sample. Only infrastructure errors fail the
            # job, and retrying those is the next tick's job, not a backoff.
            max_attempts=1,
        )

    from minions.initiative.capacity import kill_switch_on

    for p in inputs.projects:
        if not p.initiative_opt_in or kill_switch_on():
            continue
        held = scheduling_hold("initiative", p.startup)
        if held is not None:
            report.outcomes.append(
                MaterializeOutcome(
                    tenant_id=p.tenant_id,
                    project=p.project,
                    kind=JobKind.INITIATIVE,
                    action="blocked",
                    reason=STARTUP_HOLD_PREFIX + held,
                )
            )
            continue
        last = store.last_finished(p.tenant_id, JobKind.INITIATIVE, p.project)
        _ensure(
            store,
            report,
            tenant_id=p.tenant_id,
            project=p.project,
            kind=JobKind.INITIATIVE,
            dedupe_key=initiative_key(p.tenant_id, p.project),
            due=(last.run_at + _initiative_interval(p)) if last else now,
            now=now,
            # A provider outage retries once; the next day's run is the rest.
            max_attempts=2,
        )

    for p in inputs.projects:
        # A merge newer than the summary covers: rewrite it, at most every
        # PROGRESS_SUMMARY_INTERVAL, so a burst of merges makes one call.
        if p.newest_merge_at is None or (
            p.summary_through_at is not None and p.summary_through_at >= p.newest_merge_at
        ):
            continue
        last = store.last_finished(p.tenant_id, JobKind.PROGRESS_SUMMARY, p.project)
        _ensure(
            store,
            report,
            tenant_id=p.tenant_id,
            project=p.project,
            kind=JobKind.PROGRESS_SUMMARY,
            dedupe_key=progress_summary_key(p.tenant_id, p.project),
            due=(last.run_at + PROGRESS_SUMMARY_INTERVAL) if last else now,
            now=now,
            max_attempts=2,
        )

    for p in inputs.projects:
        # Backstop (dossier-at-onboarding D1): a project with no dossier and no
        # analysis ever finished gets one, at once. A finished one (succeeded
        # or dead) is not repeated: its outcome is on its run.
        if p.has_dossier or p.created_at > now - DOSSIER_BACKSTOP_GRACE:
            continue
        # S-1: for an enrolled project the generic backstop is off; its
        # analysis starts from the startup operation, not from a timer.
        if p.startup is not None and p.startup.startup_mode == "beta":
            continue
        if store.last_finished(p.tenant_id, JobKind.DOSSIER_ANALYSIS, p.project):
            continue
        _ensure(
            store,
            report,
            tenant_id=p.tenant_id,
            project=p.project,
            kind=JobKind.DOSSIER_ANALYSIS,
            dedupe_key=dossier_analysis_key(p.tenant_id, p.project),
            due=now,
            now=now,
        )

    for p in inputs.projects:
        # Dedicated close pass (D-D1): one job per (sprint, visit), from
        # the frozen window — NOT the pr_review ticker. ``enqueue``
        # dedupes on the active dedupe key, so re-materializing while a
        # visit is pending is a no-op; no catch-up burst is fired: the
        # visits are the ordinary due times, and a backlog drains over
        # successive visits under the close pass's per-visit bound.
        for due in p.close_due:
            job = store.enqueue(
                Job(
                    tenant_id=due.tenant_id,
                    project=p.project,
                    kind=JobKind.SPRINT_CLOSE,
                    run_at=due.run_at,
                    # Keyed by the decision's project name, the same name
                    # close_dues checks finished visits against: a project
                    # whose manifest name differs from its row (AaaG vs
                    # aaag) otherwise re-ran every visit on every pass.
                    dedupe_key=sprint_close_key(
                        due.tenant_id, due.project, due.decision_id, due.visit
                    ),
                    payload={
                        "source": SCHEDULER_SOURCE,
                        "decision_id": due.decision_id,
                        "visit": due.visit,
                    },
                    created_at=now,
                )
            )
            report.outcomes.append(
                MaterializeOutcome(
                    tenant_id=due.tenant_id,
                    project=p.project,
                    kind=JobKind.SPRINT_CLOSE,
                    action="enqueued" if job.run_at == due.run_at else "kept",
                    run_at=job.run_at,
                )
            )

    for t in inputs.tenants:
        if t.approved_unexecuted > 0:
            last = store.last_finished(t.tenant_id, JobKind.EXECUTE_APPROVED)
            _ensure(
                store,
                report,
                tenant_id=t.tenant_id,
                project=None,
                kind=JobKind.EXECUTE_APPROVED,
                dedupe_key=execute_sweep_key(t.tenant_id),
                due=(last.run_at + SAFETY_NET_INTERVAL) if last else now,
                now=now,
            )
        if t.unmerged_runs > 0 or t.postmerge_pending > 0 or t.dossier_waiting > 0:
            last = store.last_finished(t.tenant_id, JobKind.PR_SYNC)
            if t.unmerged_runs > 0:
                _ensure(
                    store,
                    report,
                    tenant_id=t.tenant_id,
                    project=None,
                    kind=JobKind.PR_SYNC,
                    dedupe_key=pr_sync_key(t.tenant_id),
                    due=(last.run_at + SAFETY_NET_INTERVAL) if last else now,
                    now=now,
                )
            # The crew reviews open PRs and the autonomy gates run (shadow
            # unless the operator switched autonomy on). The same job checks CI
            # on the merge commit of a crew merge, so it also runs while one waits.
            last_review = store.last_finished(t.tenant_id, JobKind.PR_REVIEW)
            _ensure(
                store,
                report,
                tenant_id=t.tenant_id,
                project=None,
                kind=JobKind.PR_REVIEW,
                dedupe_key=pr_review_key(t.tenant_id),
                due=(last_review.run_at + SAFETY_NET_INTERVAL) if last_review else now,
                now=now,
            )
        # #389: a pending proposal parks planning for its project, so it gets a
        # periodic re-check while it waits (and not once it is decided).
        # company-knowledge K-2 task 2: a tenant with a knowledge-cohort project
        # also gets this visit, flagged refresh-only, whether or not a proposal
        # is pending (same key and interval). Other tenants are unchanged.
        pending = any(
            p.tenant_id == t.tenant_id and p.pending_proposal_sprint is not None
            for p in inputs.projects
        )
        knowledge = t.knowledge_projects > 0
        if pending or knowledge:
            last_check = store.last_finished(t.tenant_id, JobKind.PROPOSAL_CHECK)
            _ensure(
                store,
                report,
                tenant_id=t.tenant_id,
                project=None,
                kind=JobKind.PROPOSAL_CHECK,
                dedupe_key=proposal_check_key(t.tenant_id),
                due=(last_check.run_at + PROPOSAL_CHECK_INTERVAL) if last_check else now,
                now=now,
                payload_updates=dict(KNOWLEDGE_REFRESH) if knowledge else None,
            )
            if knowledge:
                _flag_knowledge_refresh(store, t.tenant_id, now)

    return report


# ---- inputs from the database --------------------------------------------------


def cadence_hours(raw: dict[str, Any], name: str, floor: int = MIN_RITUAL_CADENCE_HOURS) -> int:
    """A project's cadence from its stored manifest, defaulting to weekly.

    An out-of-range value falls back to the default with a warning instead
    of dropping the project from scheduling. A valid value below ``floor``
    is raised to it: the caller picks the floor, because rituals are
    floored differently from planning. Planning no longer reads through
    here — ``load_scheduler_inputs`` resolves it through
    ``effective_cadence_hours`` (D-B); this reader remains for scrum and
    the other ritual cadences.
    """
    value = raw.get(name)
    if value is None:
        return DEFAULT_CADENCE_HOURS
    bounds = Manifest.model_fields[name].metadata
    lo = next(m.ge for m in bounds if hasattr(m, "ge"))
    hi = next(m.le for m in bounds if hasattr(m, "le"))
    try:
        hours = int(value)
    except (TypeError, ValueError):
        hours = -1
    if not lo <= hours <= hi:
        logger.warning("invalid %s=%r; using %d", name, value, DEFAULT_CADENCE_HOURS)
        return DEFAULT_CADENCE_HOURS
    if hours < floor:
        # Beta design rule 5: minionsy's manifests said 1, so each project
        # ran 168 scrums a week and paid for judgment meetings within hours
        # of a PR blocker. That blowup was scrums — rituals keep the daily
        # floor. Planning is work, not a ritual: its resolver
        # (``effective_cadence_hours``) applies the 1h floor instead.
        logger.warning(
            "%s=%d is below the %dh floor; using %d",
            name,
            hours,
            floor,
            floor,
        )
        return floor
    return hours


def sentry_repo(raw: dict[str, Any]) -> str | None:
    """The project's GitHub ``owner/name`` from its stored manifest, if any."""
    raw_source = raw.get("source")
    source: dict[str, Any] = raw_source if isinstance(raw_source, dict) else {}
    repo = str(source.get("repo") or "").strip()
    if source.get("kind") != "github" or repo.count("/") != 1 or repo.upper() == "TBD":
        return None
    return repo


def sentry_url(raw: dict[str, Any]) -> str | None:
    """The production URL Sentry may probe: only one taken from a deployment."""
    raw_deploy = raw.get("deploy")
    deploy: dict[str, Any] = raw_deploy if isinstance(raw_deploy, dict) else {}
    if deploy.get("production_url_source") != "deployment":
        return None
    url = deploy.get("production_url")
    return url if isinstance(url, str) and url.startswith("https://") else None


# Sprints approved and not finished, per (tenant, project display name): still
# waiting for the engineer run, or executed with a PR that hasn't merged or
# closed. Shared with the worker's pre-check so both agree.
IN_FLIGHT_SPRINTS_SQL = """
    SELECT d.tenant_id, d.project, MAX(d.sprint_number)
    FROM decisions d
    WHERE d.sprint_number IS NOT NULL
      AND COALESCE(d.payload->>'summary', '') NOT LIKE '%%[DRY RUN]%%'
      AND (
          d.status = 'approved'
          OR (
              d.status = 'executed'
              AND EXISTS (
                  SELECT 1 FROM engineer_runs er
                  WHERE er.decision_id = d.id::text
                    AND er.pr_url IS NOT NULL
                    AND (er.pr_state IS NULL OR er.pr_state = 'open')
              )
          )
      )
    GROUP BY d.tenant_id, d.project
"""


def initiative_opt_in(raw: dict[str, object]) -> bool:
    """The tenant manifest turns initiative on explicitly (#337)."""
    cfg = raw.get("initiative")
    return isinstance(cfg, dict) and cfg.get("enabled") is True


def launch_counted(raw: dict[str, Any], row: tuple[int, int | None] | None) -> int | None:
    """Approved sprints so far, if this project could be in launch mode; else
    None. Only projects onboarded into launch qualify, and only while the
    owner has not turned it off and ``MINIONS_LAUNCH=on``."""
    from minions.launch.mode import launch_flag_on

    if not launch_flag_on():
        return None
    if raw.get("launch_eligible") is not True or raw.get("launch_mode") == "off":
        return None
    return row[0] if row else 0


def _default_settings_store() -> Any | None:
    """The settings store the Python side already uses, or None.

    Any failure to build it reads as no store (and therefore no saved
    override), never as an error into scheduling."""
    try:
        from minions.settings.store_factory import make_settings_store

        return make_settings_store()
    except Exception:  # noqa: BLE001 - no store means no override, by design
        return None


def _saved_cadence_override(
    store: Any | None, tenant_id: UUID, project_name: str, raw: dict[str, Any]
) -> Any:
    """The project's saved HQ planning cadence, as a raw value, or None.

    Read through ``settings/derive.py`` (``load_settings`` +
    ``settings_cadence_hours``), the fail-closed read
    ``execute_approved._settings_cadence_hours`` is the model for: only a
    *saved* record is an override — a derived record is the manifest in
    disguise and the resolver reads the manifest itself — and an
    unreadable record is *no override*, never a loosened read. The value
    is returned unvalidated; ``effective_cadence_hours`` decides whether
    it is usable and falls through to the manifest when it is not.
    A stored manifest too sparse to validate falls back to a direct
    store read under the project's name, with the same fail-closed rule.
    """
    if store is None:
        return None
    try:
        manifest = Manifest.model_validate(raw)
    except Exception:  # noqa: BLE001 - a sparse stored manifest is not fatal
        manifest = None
    if manifest is not None:
        try:
            from minions.settings.derive import load_settings, settings_cadence_hours

            loaded = load_settings(store, str(tenant_id), manifest)
        except Exception:  # noqa: BLE001 - unreadable means no override
            return None
        if loaded.source != "saved":
            return None
        return settings_cadence_hours(loaded.settings)
    try:
        stored = store.get(str(tenant_id), project_name)
    except Exception:  # noqa: BLE001 - unreadable means no override
        return None
    if stored is None:
        return None
    settings = getattr(stored, "settings", stored)
    if isinstance(settings, dict):
        return settings.get("planning_cadence_hours")
    return getattr(settings, "planning_cadence_hours", None)


def sprint_key(tenant_id: object, project: str, decision_id: object) -> tuple[str, str, str]:
    """One sprint's key across tables, as text.

    ``decisions.tenant_id`` is a uuid column, while the close tables
    (``sprint_close_terminal``, ``sprint_close_receipts``) store it as
    text, so the driver hands back a UUID from one and a str from the
    other. Keyed raw, the two never compare equal: no sprint was ever
    seen as closed (its grace visit reran hourly for good) and no
    planning release ever matched (Dec 27)."""
    return (str(tenant_id), project, str(decision_id))


def _lead_info_satisfies(info: Any, decision_id: str, *, known_lead_ids: Any = None) -> bool:
    """Whether a terminal lead stage counts COMPLETE (PR-D3 (a)).

    ``info`` is the lead stage's latest receipt facts as the loader
    read them: a plain outcome string (the legacy shape — outcome rule
    only), or an ``(outcome, written_ids, reason)`` tuple / mapping.
    The rich shape requires the receipt to name the records the lead
    stage wrote — its written_ids must link the matched lead snapshot
    id for THIS decision (``sprint-lead-<decision>-…``) — or name a
    legitimate no-op. A bare ``evaluated`` with empty written_ids is a
    callback success that wrote nothing: not complete.

    PR-D3b (i): when ``known_lead_ids`` is supplied (the lead store's
    snapshot ids for this sprint's exact scope), the claimed id must
    RESOLVE against it — a prefix-shaped but fabricated id satisfies
    nothing. Production readers always supply it; an unreadable lead
    store yields an empty set and fails closed."""
    from minions.sprint_audit.close_pass import (
        SATISFYING_OUTCOMES,
        is_legitimate_noop,
        written_ids_link_lead,
    )

    if info is None:
        return False
    if isinstance(info, str):
        return info in SATISFYING_OUTCOMES
    if isinstance(info, Mapping):
        outcome = info.get("outcome")
        written = info.get("written_ids") or []
        reason = info.get("reason") or ""
    else:
        outcome, written, reason = info[0], info[1] or [], info[2] or ""
    if outcome not in SATISFYING_OUTCOMES:
        return False
    return written_ids_link_lead(
        list(written), decision_id, known_lead_ids=known_lead_ids
    ) or is_legitimate_noop(str(reason))


def lead_snapshot_ids_by_sprint() -> dict[tuple[str, str, str], set[str]]:
    """The lead store's snapshot ids keyed by sprint (PR-D3b (i)):
    real ``sprint_lead`` snapshot run ids per (tenant, project,
    decision), read from the activity store. An unreadable store
    yields {} — callers then verify against an empty set and fail
    closed (unverified leads release nothing)."""
    from minions import activity
    from minions.sprint_audit.close_pass import lead_snapshot_ids_from_entries

    try:
        entries = activity.read_events(["sprint_lead"])
    except Exception:  # noqa: BLE001 - unreadable lead store verifies nothing
        return {}
    out: dict[tuple[str, str, str], set[str]] = {}
    scopes = {
        (str(e.tenant_id), e.project, str(e.decision_id))
        for e in entries
        if e.decision_id is not None
    }
    for tenant_id, project, decision_id in scopes:
        out[sprint_key(tenant_id, project, decision_id)] = lead_snapshot_ids_from_entries(
            entries, tenant_id=tenant_id, project=project, decision_id=decision_id
        )
    return out


def closed_close_sprints(
    terminal_rows: Iterable[tuple[Any, ...]],
    lead_outcomes: dict[tuple[Any, str, str], Any],
    *,
    lead_ids_for: Any = None,
) -> set[tuple[str, str, str]]:
    """Sprints whose close is finished: a terminal receipt, and for a
    floor receipt a satisfied terminal lead stage too (PR-D3 (a): the
    lead receipt must link its lead snapshot id, not just report a
    satisfying outcome). An unverified terminal close ends the chain
    on its own (it releases nothing). Keys are text-normalized through
    :func:`sprint_key` (#719).

    PR-D3b (i): ``lead_ids_for`` (sprint key → the lead store's
    snapshot ids for that sprint) makes the link check VERIFY the
    claimed id against the store; production passes it."""
    leads = {sprint_key(*k): v for k, v in lead_outcomes.items()}
    out: set[tuple[str, str, str]] = set()
    for tid, proj, did, kind, *_rest in terminal_rows:
        key = sprint_key(tid, proj, did)
        if kind != "floor" or _lead_info_satisfies(
            leads.get(key),
            str(did),
            known_lead_ids=lead_ids_for(key) if lead_ids_for is not None else None,
        ):
            out.add(key)
    return out


def close_releases_planning(payload: object, *, audited: bool, lead_satisfied: bool) -> bool:
    """Whether a predecessor's stored terminal receipt releases planning:
    a floor receipt that says so, an audit row, and a satisfied lead."""
    if isinstance(payload, dict):
        data: dict[str, Any] = payload
    elif isinstance(payload, str | bytes) and payload:
        data = json.loads(payload)
    else:
        data = {}
    return bool(
        data.get("kind") == "floor"
        and data.get("releases_planning") is True
        and audited
        and lead_satisfied
    )


def finished_close_keys(rows: Iterable[tuple[Any, ...]], now: datetime) -> set[str]:
    """The close visits that count as done, from (dedupe_key, last
    finished_at[, finish count]) rows of finished sprint_close jobs.

    Every finished visit counts, except a grace visit that last finished
    more than ``CLOSE_RETRY_AFTER`` ago: only sprints with no terminal
    receipt reach ``close_dues``, so such a sprint's grace visit runs
    again, at most once per interval, until a terminal receipt lands.

    PR-D3 (d): the retry is BOUNDED. A grace visit that has already
    finished ``CLOSE_GRACE_MAX_FINISHES`` times counts as done for
    good — it is not re-offered on day 1, day 10 or day 100 with the
    original past cutoff. The close pass lands the sprint's explicit
    unverified exit at the attempt bound; the stop is per-key, so
    fresh work for every other sprint proceeds."""
    out: set[str] = set()
    for row in rows:
        key, finished_at = row[0], row[1]
        finishes = int(row[2]) if len(row) > 2 and row[2] is not None else 1
        if (
            key.endswith(":grace")
            and finished_at is not None
            and finished_at < now - CLOSE_RETRY_AFTER
            and finishes < CLOSE_GRACE_MAX_FINISHES
        ):
            continue
        out.add(key)
    return out


def fulfillment_sync_keys(rows: Iterable[tuple[Any, ...]], now: datetime) -> set[str]:
    """Grace keys due a fulfillment-sync visit (PR-D3 (b)): the grace
    visit last finished more than ``FULFILLMENT_SYNC_AFTER`` ago.
    ``close_dues`` spends these only on terminally closed sprints."""
    out: set[str] = set()
    for row in rows:
        key, finished_at = row[0], row[1]
        if (
            key.endswith(":grace")
            and finished_at is not None
            and finished_at < now - FULFILLMENT_SYNC_AFTER
        ):
            out.add(key)
    return out


def retro_due_keys(
    retro_rows: Iterable[tuple[Any, ...]],
    answers: Mapping[str, tuple[str, datetime]],
    job_rows: Iterable[tuple[Any, ...]],
    now: datetime,
    *,
    applied: Mapping[str, set[str]] | None = None,
    missing: Iterable[tuple[Any, ...]] = (),
    lessons_owed: Iterable[str] = (),
) -> set[str]:
    """Grace keys owed a visit for the K-4 retro.

    ``retro_rows`` are (tenant, project, decision, status, written_at) of
    saved retros; ``answers`` the newest answered sprint review per decision
    as (canonical revision, answered_at), the revision being
    ``retro.model.answer_revision``, the same one the close hook stores;
    ``applied`` the answer revisions each decision's retro already holds
    (the one included at close, and every stored owner-answer addendum);
    ``missing`` (tenant, project, decision, closed_at) for closed, pinned
    cohort sprints with no retro row at all; ``job_rows`` the finished
    sprint_close jobs (key, last finish, finish count).

    - ``pending``: owed once the last grace visit is over
      ``RETRO_RETRY_AFTER`` old, or never ran (an end-only close).
    - no row: the same, at most ``RETRO_MISSING_MAX`` grace visits and only
      within ``RETRO_ADDENDA_FOR`` of the close.
    - ``written``: owed while the newest answer's exact revision is not
      applied, for ``RETRO_ADDENDA_FOR`` after the answer (hourly the first
      day, then daily); otherwise daily for ``RETRO_ADDENDA_FOR`` after it
      was written, for late merges.
    - ``unverified`` is final and owes nothing.
    - ``lessons_owed``: decisions whose written retro has a lesson candidate
      not yet recorded and bound (K-5). Owed daily for ``LESSONS_PRODUCE_FOR``
      after the retro was written, whatever else it owes.

    Neither a finished job nor a later-saved addendum for another revision
    counts as applying an answer: only its own revision does."""
    last: dict[str, datetime] = {}
    count: dict[str, int] = {}
    for row in job_rows:
        if row[1] is not None:
            last[str(row[0])] = row[1]
        count[str(row[0])] = int(row[2]) if len(row) > 2 and row[2] is not None else 1
    held = applied or {}
    owed_lessons = {str(d) for d in lessons_owed}
    out: set[str] = set()

    def stale(key: str, gap: timedelta) -> bool:
        finished = last.get(key)
        return finished is None or finished < now - gap

    for tid, proj, did, status, written_at in retro_rows:
        key = sprint_close_key(tid, proj, did, "grace")
        if status == "pending":
            if stale(key, RETRO_RETRY_AFTER):
                out.add(key)
            continue
        if status != "written" or written_at is None:
            continue
        if (
            str(did) in owed_lessons
            and now - written_at <= LESSONS_PRODUCE_FOR
            and stale(key, FULFILLMENT_SYNC_AFTER)
        ):
            out.add(key)
        answer = answers.get(str(did))
        if (
            answer is not None
            and answer[0] not in held.get(str(did), set())
            and now - answer[1] <= RETRO_ADDENDA_FOR
        ):
            gap = (
                RETRO_RETRY_AFTER
                if now - answer[1] <= timedelta(days=1)
                else FULFILLMENT_SYNC_AFTER
            )
            if stale(key, gap):
                out.add(key)
            continue
        if now - written_at <= RETRO_ADDENDA_FOR and stale(key, FULFILLMENT_SYNC_AFTER):
            out.add(key)
    for tid, proj, did, closed_at in missing:
        key = sprint_close_key(tid, proj, did, "grace")
        if count.get(key, 0) >= RETRO_MISSING_MAX:
            continue
        if closed_at is not None and now - closed_at > RETRO_ADDENDA_FOR:
            continue
        if stale(key, RETRO_RETRY_AFTER):
            out.add(key)
    return out


def _uuid_text(value: object) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError:
        return ""


def _retro_owed_keys(
    job_rows: Sequence[tuple[Any, ...]],
    now: datetime,
    closed_sprints: set[tuple[str, str, str]],
) -> set[str]:
    """The retro keys owed, read on their own connection. Nothing is owed
    when the knowledge switch is off or the cohort is empty, and only cohort
    projects count. Any read failure (no 0069 yet) owes nothing."""
    from minions.db.connection import connect
    from minions.intelligence.cohort import read_state
    from minions.retro.model import answer_revision

    state = read_state()
    if not state.switch_on or not state.keys:
        return set()
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project_id, project, decision_id, status, written_at, "
                "owner_answer_revision, id, lessons FROM knowledge_retros "
                "WHERE status IN ('pending', 'written')"
            )
            saved = [
                r for r in cur.fetchall() if (_uuid_text(r[0]), _uuid_text(r[1])) in state.keys
            ]
            rows = [(r[0], r[2], r[3], r[4], r[5]) for r in saved]
            cur.execute("SELECT decision_id FROM knowledge_retros")
            known = {str(r[0]) for r in cur.fetchall()}
            answers: dict[str, tuple[str, datetime]] = {}
            applied: dict[str, set[str]] = {}
            if saved:
                project_of = {str(r[3]): str(r[2]) for r in saved}
                for r in saved:
                    if r[6]:
                        applied.setdefault(str(r[3]), set()).add(str(r[6]))
                cur.execute(
                    "SELECT id, project, payload->>'related_decision_id', "
                    "payload->>'answered_at' FROM questions "
                    "WHERE payload->>'kind' = 'sprint_review' AND status = 'answered' "
                    "AND payload->>'answered_at' IS NOT NULL "
                    "AND payload->>'related_decision_id' = ANY(%s)",
                    (list(project_of),),
                )
                for qid, qproj, did, raw in cur.fetchall():
                    if project_of.get(str(did)) != str(qproj):
                        continue
                    try:
                        when = datetime.fromisoformat(str(raw))
                    except ValueError:
                        continue
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=UTC)
                    prior = answers.get(str(did))
                    if prior is None or when > prior[1]:
                        answers[str(did)] = (answer_revision(qid, when), when)
                cur.execute(
                    "SELECT r.decision_id, a.source_revision FROM knowledge_retro_addenda a "
                    "JOIN knowledge_retros r ON r.id = a.retro_id "
                    "WHERE a.source_kind = 'owner_answer' AND r.decision_id = ANY(%s)",
                    (list(project_of),),
                )
                for did, rev in cur.fetchall():
                    applied.setdefault(str(did), set()).add(str(rev))
            unknown = [str(k[2]) for k in closed_sprints if str(k[2]) not in known]
            missing: list[tuple[Any, ...]] = []
            if unknown:
                cur.execute(
                    "SELECT tenant_id, project, id::text, "
                    "COALESCE(structured_plan, payload->'structured_plan')->'knowledge'->>'tenant_id', "
                    "COALESCE(structured_plan, payload->'structured_plan')->'knowledge'->>'project_id', "
                    "payload->>'close_window_end' FROM decisions WHERE id::text = ANY(%s) "
                    "AND COALESCE(structured_plan, payload->'structured_plan')"
                    "->'knowledge'->>'enabled' = 'true'",
                    (unknown,),
                )
                for t, proj, did, pin_t, pin_p, end in cur.fetchall():
                    if (_uuid_text(pin_t), _uuid_text(pin_p)) not in state.keys:
                        continue
                    if not _uuid_text(t) or _uuid_text(t) != _uuid_text(pin_t):
                        continue
                    try:
                        closed_at = datetime.fromisoformat(end) if end else None
                    except ValueError:
                        closed_at = None
                    missing.append((t, proj, did, closed_at))
    except Exception:  # noqa: BLE001 - retro scheduling never breaks the scheduler
        return set()
    owed = _lessons_owed(saved, now)
    return retro_due_keys(
        rows, answers, job_rows, now, applied=applied, missing=missing, lessons_owed=owed
    )


def _lessons_owed(saved: Sequence[tuple[Any, ...]], now: datetime) -> set[str]:
    """Decisions whose written retro (within ``LESSONS_PRODUCE_FOR``) has
    more lesson candidates than lesson bindings (K-5, #815 r2). Bindings are
    tenant-scoped, so each tenant's are read in its own scope. A tenant whose
    bindings can't be read owes nothing (the scheduler never breaks)."""
    from minions.db.connection import connect, tenant_scope
    from minions.lessons.provenance import candidate_item

    by_tenant: dict[str, dict[str, tuple[str, set[str]]]] = {}
    for r in saved:
        status, written_at, retro_id, lessons = r[4], r[5], r[7], r[8]
        if status != "written" or written_at is None:
            continue
        if now - written_at > LESSONS_PRODUCE_FOR:
            continue
        expected = {candidate_item(c) for c in (lessons or []) if isinstance(c, dict)}
        expected.discard("")
        tid = _uuid_text(r[0])
        if tid and expected:
            by_tenant.setdefault(tid, {})[str(retro_id)] = (str(r[3]), expected)
    owed: set[str] = set()
    for tid, retros in by_tenant.items():
        try:
            with tenant_scope(tid), connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT source_ref::text, source_item FROM lesson_bindings "
                    "WHERE tenant_id = %s AND source_kind = 'retro' AND source_ref::text = ANY(%s)",
                    (tid, list(retros)),
                )
                bound: dict[str, set[str]] = {}
                for ref, item in cur.fetchall():
                    bound.setdefault(str(ref), set()).add(str(item))
        except Exception:  # noqa: BLE001 - unreadable bindings owe nothing
            continue
        # #815 r3 (Dot): owed until every expected candidate is bound, by
        # identity; two bindings of one candidate never stand in for another.
        for retro_id, (did, expected) in retros.items():
            if not expected <= bound.get(retro_id, set()):
                owed.add(did)
    return owed


def close_dues(
    close_rows: Iterable[tuple[Any, ...]],
    *,
    closed_sprints: set[tuple[Any, str, str]],
    finished_keys: set[str],
    cadence_by_project: dict[tuple[Any, str], int],
    sync_keys: set[str] | frozenset[str] = frozenset(),
) -> dict[tuple[Any, str], list[SprintCloseDue]]:
    """The close visits still to run, per project.

    A sprint with a terminal close receipt is done. A visit whose job
    already finished (succeeded or dead) is done too: ``enqueue`` dedupes
    only against ACTIVE jobs, so without this every scheduler pass
    re-enqueued every finished visit of every sprint still lacking a
    terminal receipt (about 200 sprint_close jobs an hour on Dec 26,
    which starved execute_approved and pr_review for the tenant).

    PR-D3 (b): a CLOSED sprint whose grace key is in ``sync_keys``
    (its last grace visit finished more than FULFILLMENT_SYNC_AFTER
    ago) gets exactly one grace due — the fulfillment-sync visit. The
    close pass's chain does not re-run for it (its terminal receipt
    satisfies every key); only late merges append fulfillments."""
    from minions.sprint_audit.close_pass import due_times as _close_due_times
    from minions.sprints.window import SprintWindow as _SprintWindow

    closed = {sprint_key(*k) for k in closed_sprints}
    out: dict[tuple[Any, str], list[SprintCloseDue]] = {}
    for tid, proj, did, resolved_at, created_at, fstart, fend in close_rows:
        if sprint_key(tid, proj, did) in closed:
            if sprint_close_key(tid, proj, did, "grace") in sync_keys:
                try:
                    end = (
                        datetime.fromisoformat(fend)
                        if fend
                        else (resolved_at or created_at)
                        + timedelta(
                            hours=cadence_by_project.get((tid, proj), DEFAULT_CADENCE_HOURS)
                        )
                    )
                    out.setdefault((tid, proj), []).append(
                        SprintCloseDue(
                            tenant_id=tid,
                            project=proj,
                            decision_id=str(did),
                            visit="grace",
                            run_at=end,
                        )
                    )
                except Exception:  # noqa: BLE001 - one bad row never breaks scheduling
                    continue
            continue
        try:
            if fstart and fend:
                window = _SprintWindow(
                    start=datetime.fromisoformat(fstart), end=datetime.fromisoformat(fend)
                )
            else:
                start = resolved_at or created_at
                hours = cadence_by_project.get((tid, proj), DEFAULT_CADENCE_HOURS)
                window = _SprintWindow(start=start, end=start + timedelta(hours=hours))
            for visit, run_at in _close_due_times(window).items():
                if sprint_close_key(tid, proj, did, visit) in finished_keys:
                    continue
                out.setdefault((tid, proj), []).append(
                    SprintCloseDue(
                        tenant_id=tid,
                        project=proj,
                        decision_id=str(did),
                        visit=visit,
                        run_at=run_at,
                    )
                )
        except Exception:  # noqa: BLE001 - one bad row never breaks scheduling
            continue
    return out


def _knowledge_projects(tenant_id: UUID) -> int:
    """How many of the tenant's projects the knowledge cohort names (env)."""
    from minions.intelligence.cohort import enabled_projects

    try:
        return len(enabled_projects(str(tenant_id)))
    except Exception:  # noqa: BLE001 - an unreadable cohort is no cohort
        return 0


def load_scheduler_inputs(settings_store: Any = None) -> SchedulerInputs:
    """Read every tenant project and the decision/run counts the scheduler
    needs. Unscoped (it spans tenants). The founder is excluded unless the
    worker owns it (``MINIONS_FOUNDER_ON_WORKER``, beta design rule 1).

    Each project's planning cadence is filled from the one resolver
    (``effective_cadence_hours``: saved settings → manifest → 168),
    reading the saved settings per tenant project through
    ``settings_store`` (default: the factory's store)."""
    from minions.db.connection import connect
    from minions.tenants import founder_on_worker

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT tp.tenant_id, tp.project, tp.created_at, tp.manifest_json
            FROM tenant_projects tp
            JOIN tenants t ON t.tenant_id = tp.tenant_id
            WHERE NOT t.founder OR %s
            """,
            (founder_on_worker(),),
        )
        project_rows = cur.fetchall()
        cur.execute(
            f"""
            SELECT tenant_id, project, MAX({PENDING_SPRINT_NUMBER_SQL})
            FROM decisions
            WHERE {PENDING_PROPOSAL_SQL}
            GROUP BY tenant_id, project
            """
        )
        pending = {(r[0], r[1]): int(r[2]) for r in cur.fetchall()}
        cur.execute(
            """
            SELECT tenant_id, project, MAX(resolved_at)
            FROM decisions
            WHERE status <> 'pending' AND sprint_number IS NOT NULL
              AND resolved_at IS NOT NULL
            GROUP BY tenant_id, project
            """
        )
        resolved = {(r[0], r[1]): r[2] for r in cur.fetchall()}
        cur.execute(
            f"""
            SELECT DISTINCT tenant_id, project
            FROM decisions
            WHERE {EVER_PROPOSED_SQL}
            """
        )
        ever_proposed = {(r[0], r[1]) for r in cur.fetchall()}
        cur.execute(IN_FLIGHT_SPRINTS_SQL)
        in_flight = {(r[0], r[1]): int(r[2]) for r in cur.fetchall()}
        cur.execute(
            """
            SELECT tenant_id, project,
                   COUNT(DISTINCT sprint_number) FILTER (WHERE status IN ('approved', 'executed')),
                   MAX(sprint_number) FILTER (WHERE status = 'approved')
            FROM decisions
            WHERE sprint_number IS NOT NULL
              AND type <> 'dossier_merge'
              AND COALESCE(payload->>'summary', '') NOT LIKE '%%[DRY RUN]%%'
            GROUP BY tenant_id, project
            """
        )
        launch_rows = {
            (r[0], r[1]): (int(r[2]), int(r[3]) if r[3] is not None else None)
            for r in cur.fetchall()
        }
        cur.execute(
            """
            SELECT d.tenant_id, COUNT(*)
            FROM decisions d
            WHERE d.status = 'approved'
              AND d.type <> 'dossier_merge'
              AND COALESCE(d.payload->>'summary', '') NOT LIKE '%%[DRY RUN]%%'
              AND NOT EXISTS (
                  SELECT 1 FROM engineer_runs er WHERE er.decision_id = d.id::text
              )
            GROUP BY d.tenant_id
            """
        )
        approved = {r[0]: int(r[1]) for r in cur.fetchall()}
        cur.execute(
            """
            SELECT tenant_id, COUNT(*)
            FROM engineer_runs
            WHERE pr_url IS NOT NULL AND (pr_state IS NULL OR pr_state = 'open')
            GROUP BY tenant_id
            """
        )
        unmerged = {r[0]: int(r[1]) for r in cur.fetchall()}
        cur.execute(
            """
            SELECT a.tenant_id, COUNT(*)
            FROM activity_log a
            WHERE a.event = 'autonomous_action'
              AND a.payload->>'action' = 'merge'
              AND a.payload->>'outcome' = 'merge'
              AND a.payload->>'shadow' = 'false'
              AND a.ts > NOW() - INTERVAL '24 hours'
              AND NOT EXISTS (
                  SELECT 1 FROM activity_log b
                  WHERE b.tenant_id = a.tenant_id AND b.event = 'autonomous_action'
                    AND b.payload->>'action' = 'post_merge_check'
                    AND b.decision_id = a.decision_id
              )
            GROUP BY a.tenant_id
            """
        )
        postmerge = {r[0]: int(r[1]) for r in cur.fetchall()}
        cur.execute(
            """
            SELECT tenant_id, COUNT(*)
            FROM decisions
            WHERE type = 'dossier_merge'
              AND (status IN ('pending', 'approved')
                   OR (status = 'rejected' AND payload->>'dossier_pr_closed_at' IS NULL))
            GROUP BY tenant_id
            """
        )
        dossier_waiting = {r[0]: int(r[1]) for r in cur.fetchall()}
        cur.execute(
            """
            SELECT tenant_id, project, MAX((payload->>'merged_at')::timestamptz)
            FROM engineer_runs
            WHERE pr_state = 'merged' AND payload->>'merged_at' IS NOT NULL
            GROUP BY tenant_id, project
            """
        )
        newest_merge = {(r[0], r[1]): r[2] for r in cur.fetchall()}
        cur.execute("SELECT tenant_id, project, through_merged_at FROM project_summaries")
        summary_through = {(r[0], r[1]): r[2] for r in cur.fetchall()}
        # The owner's onboarding Q&A is not the crew's analysis (onboarding-v2 D5).
        cur.execute(
            """
            SELECT DISTINCT tenant_id, project FROM dossier_drafts
            WHERE COALESCE(payload->>'crew_version', '') <> 'onboarding-qa/v1'
            """
        )
        with_dossier = {(r[0], r[1]) for r in cur.fetchall()}

    # Dedicated close pass (D-D1): due visits per project, from each
    # sprint's frozen window when one is on the decision's payload, else
    # the window derived from its approval time + the resolved cadence.
    # Sprints that already carry a terminal close receipt are done.
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT tenant_id, project, id, resolved_at, created_at,
                       payload->>'close_window_start', payload->>'close_window_end'
                FROM decisions
                WHERE status IN ('approved', 'executed') AND sprint_number IS NOT NULL
                  AND COALESCE(payload->>'summary', '') NOT LIKE '%%[DRY RUN]%%'
                """
            )
            close_rows = cur.fetchall()
            # A visit whose job finished runs once (see close_dues), save
            # the hourly grace retry for a sprint still open (see
            # finished_close_keys).
            cur.execute(
                "SELECT dedupe_key, MAX(finished_at), COUNT(*) FROM jobs "
                "WHERE kind = %s AND status IN ('succeeded', 'dead') GROUP BY dedupe_key",
                (JobKind.SPRINT_CLOSE.value,),
            )
            job_rows = cur.fetchall()
            _now = datetime.now(tz=UTC)
            finished_keys = finished_close_keys(job_rows, _now)
            sync_keys = fulfillment_sync_keys(job_rows, _now)
            try:
                # A sprint is done once its terminal receipt is written AND
                # its close chain finished: the floor stage writes the
                # terminal receipt, so a later stage that failed (the lead,
                # which planning release waits on) must still be visited.
                cur.execute(
                    "SELECT tenant_id, project, decision_id, kind FROM sprint_close_terminal"
                )
                terminal_rows = cur.fetchall()
                cur.execute(
                    "SELECT DISTINCT ON (tenant_id, project, decision_id) "
                    "tenant_id, project, decision_id, outcome, written_ids, reason "
                    "FROM sprint_close_receipts "
                    "WHERE phase = 'terminal' AND stage = 'lead' "
                    "ORDER BY tenant_id, project, decision_id, seq DESC"
                )
                lead_outcomes = {}
                for r in cur.fetchall():
                    written = r[4] if isinstance(r[4], list) else json.loads(r[4] or "[]")
                    lead_outcomes[(r[0], r[1], str(r[2]))] = (r[3], list(written), r[5] or "")
                # PR-D3b (i): verify claimed lead ids against the lead
                # store, not the prefix alone.
                _lead_ids = lead_snapshot_ids_by_sprint()
                closed_sprints = closed_close_sprints(
                    terminal_rows,
                    lead_outcomes,
                    lead_ids_for=lambda key: _lead_ids.get(key, set()),
                )
            except Exception:  # noqa: BLE001 - table lands with migration 0058
                closed_sprints = set()
    except Exception:  # noqa: BLE001 - close scheduling never breaks the scheduler
        close_rows = []
        closed_sprints = set()
        finished_keys = set()
        sync_keys = set()
        job_rows = []
    # K-4: closed sprints whose retro is owed a visit (cohort projects only).
    if closed_sprints:
        sync_keys = set(sync_keys) | _retro_owed_keys(
            job_rows, datetime.now(tz=UTC), closed_sprints
        )
    cadence_by_project: dict[tuple[Any, str], int] = {}
    for tenant_id, project, _created_at, manifest_json in project_rows:
        raw0 = manifest_json if isinstance(manifest_json, dict) else json.loads(manifest_json)
        cadence_by_project[(tenant_id, raw0.get("name") or project)] = effective_cadence_hours(
            raw0,
            settings_override=None,
        )
    close_due_by_project = close_dues(
        close_rows,
        closed_sprints=closed_sprints,
        finished_keys=finished_keys,
        cadence_by_project=cadence_by_project,
        sync_keys=sync_keys,
    )

    # Planning gate release (PR-C): for each in-flight predecessor,
    # resolve — from stored records ONLY (no GitHub calls) — whether a
    # committed, linked terminal receipt releases planning, and
    # whether the owner released it over an unverified close. Any
    # read failure leaves both False: the pre-existing in-flight
    # block, visibly, for that project only.
    prior_close_verified: dict[tuple[Any, str], bool] = {}
    prior_owner_released: dict[tuple[Any, str], bool] = {}
    prior_owner_answer_not_released: dict[tuple[Any, str], bool] = {}
    if in_flight:
        try:
            with connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT tenant_id, project, id, sprint_number FROM decisions "
                    "WHERE status IN ('approved', 'executed') AND sprint_number IS NOT NULL"
                )
                pred_ids: dict[tuple[Any, str], str] = {}
                for tid, proj, did, snum in cur.fetchall():
                    if in_flight.get((tid, proj)) == snum:
                        pred_ids[(tid, proj)] = str(did)
                cur.execute(
                    "SELECT tenant_id, project, decision_id, payload FROM sprint_close_terminal"
                )
                terminals = {sprint_key(r[0], r[1], r[2]): r[3] for r in cur.fetchall()}
                cur.execute("SELECT DISTINCT tenant_id, decision_id FROM sprint_audits")
                audit_ids = {(str(r[0]), str(r[1])) for r in cur.fetchall()}
                cur.execute(
                    "SELECT tenant_id, project, decision_id, stage, outcome, "
                    "written_ids, reason "
                    "FROM sprint_close_receipts WHERE phase = 'terminal' ORDER BY seq"
                )
                lead_ok: dict[tuple[str, str, str], bool] = {}
                _gate_lead_ids = lead_snapshot_ids_by_sprint()
                for tid, proj, did, stage, outcome, written_raw, reason in cur.fetchall():
                    if stage == "lead":
                        # PR-D3 (a): release requires the lead receipt to
                        # LINK its matched lead snapshot id — a callback
                        # success (outcome alone) is not a release.
                        # PR-D3b (i): the id must RESOLVE in the lead store.
                        written = (
                            written_raw
                            if isinstance(written_raw, list)
                            else json.loads(written_raw or "[]")
                        )
                        _key = sprint_key(tid, proj, did)
                        lead_ok[_key] = _lead_info_satisfies(
                            (outcome, list(written), reason or ""),
                            str(did),
                            known_lead_ids=_gate_lead_ids.get(_key, set()),
                        )
                cur.execute("SELECT tenant_id, project, id, status, payload FROM questions")
                qrows = cur.fetchall()
            from minions.sprint_audit.gate_release import (
                owner_release_answer_status,
                release_questions_by_scope,
            )

            questions = release_questions_by_scope(qrows)
            for key, did in pred_ids.items():
                prior_close_verified[key] = close_releases_planning(
                    terminals.get(sprint_key(key[0], key[1], did)),
                    audited=(str(key[0]), did) in audit_ids,
                    lead_satisfied=lead_ok.get(sprint_key(key[0], key[1], did)) is True,
                )
                release_status = owner_release_answer_status(
                    questions.get((str(key[0]), key[1]), []), did, project=key[1]
                )
                prior_owner_released[key] = release_status == "released"
                prior_owner_answer_not_released[key] = release_status == "not_released"
        except Exception:  # noqa: BLE001 - close tables may predate 0058: pre-existing behavior
            prior_close_verified = {}
            prior_owner_released = {}
            prior_owner_answer_not_released = {}

    # beta-startup-lifecycle S-2: every project's startup facts. A legacy
    # project answers from its row; a failed read holds every project's
    # gated work with a visible reason rather than reading as legacy.
    startup_facts: dict[tuple[Any, str], StartupFacts] = {}
    startup_read_failed = False
    try:
        from minions.startup.gate import facts_by_project

        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project, project_id, startup_mode, current_generation "
                "FROM tenant_projects"
            )
            startup_facts = facts_by_project(cur, cur.fetchall())
    except Exception:  # noqa: BLE001 - recorded on each project as a held read
        logger.warning("startup facts unreadable; gated work is held", exc_info=True)
        startup_read_failed = True

    def _facts(tenant_id: Any, project: str) -> StartupFacts:
        if startup_read_failed:
            return StartupFacts(
                startup_mode=None, current_generation=None, record=None, read_failed=True
            )
        return startup_facts.get(
            (tenant_id, project),
            StartupFacts(startup_mode=None, current_generation=None, record=None),
        )

    projects: list[ProjectInput] = []
    tenant_ids: list[UUID] = []
    store = settings_store
    store_resolved = settings_store is not None
    for tenant_id, project, created_at, manifest_json in project_rows:
        raw = manifest_json if isinstance(manifest_json, dict) else json.loads(manifest_json)
        # Jobs are keyed by the tenant_projects slug, but decisions record the
        # manifest's display name, and the two can differ.
        name = raw.get("name") or project
        if not store_resolved:
            # Built lazily, once, and only when a project actually needs
            # its saved settings read; a failure leaves store as None.
            store = _default_settings_store()
            store_resolved = True
        projects.append(
            ProjectInput(
                tenant_id=tenant_id,
                project=project,
                created_at=created_at,
                # The one resolver (D-B): saved HQ cadence, else the
                # manifest's, else 168 — the same value the sprint
                # window resolves for this project.
                planning_cadence_hours=effective_cadence_hours(
                    raw,
                    settings_override=_saved_cadence_override(store, tenant_id, name, raw),
                ),
                scrum_cadence_hours=cadence_hours(raw, "scrum_cadence_hours"),
                pending_proposal_sprint=pending.get((tenant_id, name)),
                last_proposal_resolved_at=resolved.get((tenant_id, name)),
                in_flight_sprint=in_flight.get((tenant_id, name)),
                sentry_repo=sentry_repo(raw),
                sentry_url=sentry_url(raw),
                initiative_opt_in=initiative_opt_in(raw),
                launch_counted=launch_counted(raw, launch_rows.get((tenant_id, name))),
                launch_extended=raw.get("launch_extended") is True,
                newest_merge_at=newest_merge.get((tenant_id, name)),
                summary_through_at=summary_through.get((tenant_id, name)),
                has_dossier=(tenant_id, name) in with_dossier,
                launch_unexecuted_sprint=(launch_rows.get((tenant_id, name)) or (0, None))[1],
                ever_proposed=(tenant_id, name) in ever_proposed,
                prior_close_verified=prior_close_verified.get((tenant_id, name), False),
                prior_owner_released=prior_owner_released.get((tenant_id, name), False),
                prior_owner_answer_not_released=prior_owner_answer_not_released.get(
                    (tenant_id, name), False
                ),
                launch_brief_ready=has_saved_brief(raw),
                close_due=tuple(close_due_by_project.get((tenant_id, name), ())),
                startup=_facts(tenant_id, project),
            )
        )
        if tenant_id not in tenant_ids:
            tenant_ids.append(tenant_id)

    tenants = [
        TenantInput(
            tenant_id=tid,
            approved_unexecuted=approved.get(tid, 0),
            unmerged_runs=unmerged.get(tid, 0),
            postmerge_pending=postmerge.get(tid, 0),
            dossier_waiting=dossier_waiting.get(tid, 0),
            knowledge_projects=_knowledge_projects(tid),
        )
        for tid in tenant_ids
    ]
    return SchedulerInputs(projects=projects, tenants=tenants)
