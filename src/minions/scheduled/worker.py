"""Tenant job worker: claims due jobs and runs them (epic #212, WS3).

Contract: ``openspec/changes/tenant-control-plane/design.md`` C5.

One ``run_worker_once`` pass, which is what ``minions worker --once`` runs:

1. ``materialize`` (the scheduler) keeps the next occurrences queued. A
   scheduler failure is reported but does not stop due jobs from running.
2. ``reap_stale`` returns jobs from dead workers to the queue.
3. Claim **one** job (A19), run it, finish it, then claim the next, until
   nothing is due or the time budget is spent.

Each job runs inside ``tenant_scope``, with a heartbeat thread beating every
60 s, because crew calls block the main thread. Handlers report through
exceptions:

* ``JobFailedError`` (or any other exception) is a failed attempt: retry with
  backoff, or dead.
* ``JobDeferredError`` means "not now, not my fault" (the tenant's execute lock is
  busy, or a dated backoff whose deadline the error carries): the attempt is
  refunded and the same job is rescheduled, at the deadline when one is known.
* Returning a string completes the job with that ``outcome`` note.

The ritual entry points catch per-project errors and *return* them, so the
handlers here translate an ``error`` outcome into ``JobFailedError`` (A14), while
budget throttling counts as success (A16). Every outcome writes an activity
row, and a dead job also notifies the operator.

The concrete entry points are injected by the ``worker`` CLI command. This
module only imports the database for the small helpers at the bottom.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from minions.activity import ActivityEntry
from minions.db.connection import tenant_scope
from minions.db.enforcement import execution_allowed, execution_role
from minions.jobs.models import Job, JobKind, JobLostError, JobStatus
from minions.jobs.store import JobStore
from minions.runs.api import RunHandle, activate, load_run, start_run
from minions.runs.model import Failure, FailureKind
from minions.runs.store import RunStoreLike

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SECONDS = 60.0
EXECUTE_LOCK_RETRY = timedelta(minutes=2)
DEFAULT_MAX_SECONDS = 1200


class JobFailedError(Exception):
    """A handler's work failed in a way the job should retry."""


class JobBlockedError(JobFailedError):
    """The work was stopped by a guardrail; retrying cannot change that (#410).

    The job ends ``dead`` at once, with the guardrail's reason, instead of
    retrying into a later "already has a run" skip that would read as success.
    """


class JobDeferredError(Exception):
    """A handler cannot run yet for reasons that aren't the job's fault."""

    def __init__(
        self,
        reason: str,
        delay: timedelta = EXECUTE_LOCK_RETRY,
        *,
        retry_at: datetime | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.delay = delay
        # An authoritative deadline when the caller knows one (a backoff
        # expiry, #543): the worker defers the job to it instead of
        # now + delay, so the next run lands when the wait actually ends.
        self.retry_at = retry_at


# Kinds that succeed many times a day and write no "done" activity row: a
# Site Sentry tick every 10 minutes would bury the feed (#262). Their
# failures are still recorded, and Sentry reports state changes itself.
QUIET_SUCCESS_KINDS: frozenset[JobKind] = frozenset(
    {JobKind.SITE_SENTRY, JobKind.PROPOSAL_CHECK, JobKind.PROGRESS_SUMMARY}
)

Handler = Callable[[Job], str | None]


class Notifier(Protocol):
    def notify_text(self, *, subject: str, body: str) -> None: ...


@dataclass
class WorkerDeps:
    store: JobStore
    handlers: Mapping[JobKind, Handler]
    materialize: Callable[[datetime], Any] | None = None
    record_activity: Callable[[ActivityEntry], None] | None = None
    notifier: Notifier | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(tz=UTC))
    monotonic: Callable[[], float] = time.monotonic
    heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS
    allow_forced_errors: bool = False
    # Run records (openspec run-records task 2): every claimed job is a run.
    # None records nothing (tests); the CLI passes ``make_run_store()``.
    run_store: RunStoreLike | None = None


@dataclass
class JobResult:
    job_id: UUID
    kind: JobKind
    tenant_id: UUID
    project: str | None
    status: str  # succeeded | retrying | dead | deferred | lost
    detail: str | None = None


@dataclass
class WorkerReport:
    results: list[JobResult] = field(default_factory=list)
    materialize_error: str | None = None
    reaped: int = 0
    stopped_for_time: bool = False
    # One Source of Truth PR 4 (D4 handoff): this process is fenced to
    # enqueue-only, so the pass produced queue rows but claimed nothing.
    skipped_for_role: bool = False

    def count(self, status: str) -> int:
        return sum(1 for r in self.results if r.status == status)


# ---- the loop ----------------------------------------------------------------


def run_worker_once(
    deps: WorkerDeps, *, worker_id: str, max_seconds: float = DEFAULT_MAX_SECONDS
) -> WorkerReport:
    """Drain the jobs that are due now, one at a time, within ``max_seconds``."""
    report = WorkerReport()
    started = deps.monotonic()

    if deps.materialize is not None:
        try:
            deps.materialize(deps.clock())
        except Exception as e:  # noqa: BLE001 — due jobs still run
            logger.exception("scheduler failed")
            report.materialize_error = f"{type(e).__name__}: {e}"

    if not execution_allowed():
        # D4 handoff fence (PR 4): an enqueue-only process preserves
        # arrivals in the canonical queue (materialize above) but never
        # claims, reaps, or executes. Dark by default — the role is set
        # per deployment at the cutover gate, never by this code.
        logger.warning(
            "worker pass fenced: execution_role=%s — jobs materialized, none claimed",
            execution_role(),
        )
        report.skipped_for_role = True
        return report

    report.reaped = deps.store.reap_stale(now=deps.clock())

    while True:
        if deps.monotonic() - started >= max_seconds:
            report.stopped_for_time = True
            break
        claimed = deps.store.claim_due(worker_id=worker_id, now=deps.clock(), limit=1)
        if not claimed:
            break
        report.results.append(_run_job(deps, claimed[0], worker_id))
    return report


def _run_job(deps: WorkerDeps, job: Job, worker_id: str) -> JobResult:
    def result(status: str, detail: str | None = None) -> JobResult:
        return JobResult(job.id, job.kind, job.tenant_id, job.project, status, detail)

    job_started = deps.monotonic()
    run = _job_run(deps, job)
    stop = threading.Event()
    beat = threading.Thread(
        target=_heartbeat_loop,
        args=(deps, job.id, worker_id, stop),
        name=f"heartbeat-{job.id}",
        daemon=True,
    )
    beat.start()
    try:
        try:
            with _active(run):
                outcome = _invoke(deps, job)
        except JobDeferredError as deferred:
            now = deps.clock()
            until = deferred.retry_at
            if until is None or until <= now:
                # No known deadline (or a stale one): fall back to the
                # delay, so a deferral never lands in the past and spins.
                until = now + deferred.delay
            deps.store.defer(
                job.id,
                until,
                reason=f"deferred: {deferred.reason}",
                worker_id=worker_id,
            )
            if run is not None:
                run.wait("retry_at", f"Deferred: {deferred.reason}"[:200], ref=until.isoformat())
            return result("deferred", deferred.reason)
        except Exception as e:  # noqa: BLE001 — every failure is recorded on the job
            error = str(e) if isinstance(e, JobFailedError) else f"{type(e).__name__}: {e}"
            failed = deps.store.fail(
                job.id,
                error,
                now=deps.clock(),
                worker_id=worker_id,
                final=isinstance(e, JobBlockedError),
            )
            dead = failed.status == JobStatus.DEAD
            if run is not None:
                _record_failure(run, job, e, failed.last_error or error, dead=dead)
            _record(
                deps,
                failed,
                "job_dead" if dead else "job_retrying",
                error=failed.last_error,
                seconds=deps.monotonic() - job_started,
            )
            if dead:
                _notify_dead(deps, failed)
            return result("dead" if dead else "retrying", failed.last_error)
        deps.store.complete(job.id, outcome, worker_id=worker_id, now=deps.clock())
        if run is not None:
            if outcome:
                run.note(str(outcome)[:300])
            run.succeed()
        if job.kind not in QUIET_SUCCESS_KINDS:
            _record(
                deps,
                job,
                "job_succeeded",
                outcome=outcome,
                seconds=deps.monotonic() - job_started,
            )
        return result("succeeded", outcome)
    except JobLostError as lost:
        # Reaped while running (heartbeat missed); another worker may own it now.
        logger.warning("job %s lost: %s", job.id, lost)
        if run is not None:
            run.note(f"lost by this worker: {lost}"[:300])
        return result("lost", str(lost))
    finally:
        stop.set()
        beat.join(timeout=5)


def _failure_kind(e: BaseException) -> FailureKind:
    """Whose problem the failure is (run-records D4). A guardrail refusal is
    policy; a handler's own failure is the work; anything else broke on our
    side and is machinery, which the system retries and never hands the owner."""
    explicit = getattr(e, "kind", None)
    if explicit in ("machinery", "work", "policy"):
        return explicit  # type: ignore[no-any-return]
    if isinstance(e, JobBlockedError):
        return "policy"
    if isinstance(e, JobFailedError):
        return getattr(e, "kind", None) or "work"
    return "machinery"


def _job_run(deps: WorkerDeps, job: Job) -> RunHandle | None:
    """The job's run: its id is the job's id, so a retry continues the same run."""
    if deps.run_store is None:
        return None
    tenant = str(job.tenant_id)
    existing = load_run(tenant, job.id, store=deps.run_store)
    if existing is not None:
        return existing.start()
    return start_run(
        "job",
        f"{job.kind.value.replace('_', ' ')} job" + (f" for {job.project}" if job.project else ""),
        tenant_id=tenant,
        project=job.project,
        inherit_parent=False,
        subject={"job_id": str(job.id), "job_kind": job.kind.value},
        actor="worker",
        store=deps.run_store,
        clock=deps.clock,
        run_id=job.id,
    )


def _record_failure(run: RunHandle, job: Job, e: BaseException, error: str, *, dead: bool) -> None:
    failure = Failure(
        step=f"job.{job.kind.value}",
        kind=_failure_kind(e),
        summary=error[:300] or type(e).__name__,
        attempt=max(1, run.run.attempts),
    )
    if dead:
        run.fail(failure.step, failure.kind, failure.summary)
    else:
        run.retried(failure)


@contextmanager
def _active(run: RunHandle | None) -> Iterator[None]:
    if run is None:
        yield
        return
    with activate(run):
        yield


def _invoke(deps: WorkerDeps, job: Job) -> str | None:
    forced = job.payload.get("force_error")
    if forced and deps.allow_forced_errors:
        # Acceptance-test hook (tasks.md 3.3a): only honoured when the worker
        # runs with MINIONS_ALLOW_FORCED_JOB_ERRORS=1.
        raise JobFailedError(str(forced))
    handler = deps.handlers.get(job.kind)
    if handler is None:
        raise JobFailedError(f"no handler for job kind {job.kind}")
    with tenant_scope(str(job.tenant_id)):
        return handler(job)


def _heartbeat_loop(deps: WorkerDeps, job_id: UUID, worker_id: str, stop: threading.Event) -> None:
    while not stop.wait(deps.heartbeat_interval):
        try:
            deps.store.heartbeat(job_id, worker_id=worker_id, now=deps.clock())
        except JobLostError:
            return
        except Exception:  # noqa: BLE001 — a missed beat is retried next interval
            logger.warning("heartbeat for job %s failed", job_id, exc_info=True)


def _record(
    deps: WorkerDeps,
    job: Job,
    event: str,
    *,
    outcome: str | None = None,
    error: str | None = None,
    seconds: float | None = None,
) -> None:
    if deps.record_activity is None:
        return
    extra: dict[str, Any] = {
        "job_id": str(job.id),
        "kind": job.kind.value,
        "attempt": job.attempts,
        "max_attempts": job.max_attempts,
    }
    if outcome:
        extra["outcome"] = outcome
    # Launch report (always-busy-crew task 2): how long the handler ran and
    # which Actions run hosted it. `jobs.claimed_at` is cleared on completion,
    # so this event is the only durable record of either.
    if seconds is not None:
        extra["duration_seconds"] = round(max(seconds, 0.0), 3)
    actions_run = os.environ.get("GITHUB_RUN_ID")
    if actions_run:
        extra["actions_run_id"] = actions_run
        extra["actions_run_attempt"] = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    if event == "job_retrying":
        extra["next_run_at"] = job.run_at.isoformat()
    try:
        deps.record_activity(
            ActivityEntry(
                timestamp=deps.clock(),
                event=event,  # type: ignore[arg-type]
                run_id=f"job-{job.id}-{job.attempts}",
                crew=f"job:{job.kind.value}",
                project=job.project or "",
                decision_id=str(job.payload.get("decision_id") or ""),
                agents=(),
                error=error,
                tenant_id=str(job.tenant_id),
                extra=extra,
            )
        )
    except Exception:  # noqa: BLE001 — the queue row is the record of truth
        logger.warning("could not write activity for job %s", job.id, exc_info=True)


def _notify_dead(deps: WorkerDeps, job: Job) -> None:
    if deps.notifier is None:
        return
    subject = f"[minions] job dead: {job.kind.value} for {job.project or job.tenant_id}"
    body = (
        f"A tenant job ran out of retries and needs attention.\n\n"
        f"job:     {job.id}\n"
        f"tenant:  {job.tenant_id}\n"
        f"project: {job.project or '-'}\n"
        f"kind:    {job.kind.value}\n"
        f"tries:   {job.attempts} of {job.max_attempts}\n\n"
        f"last error:\n{job.last_error or '(none)'}\n"
    )
    try:
        deps.notifier.notify_text(subject=subject, body=body)
    except Exception:  # noqa: BLE001 — never let a notification failure lose the job state
        logger.warning("could not notify about dead job %s", job.id, exc_info=True)


# ---- handlers ---------------------------------------------------------------


def _manifest_missing(job: Job) -> str:
    """Why the job's manifest wasn't there: its load error if it had one (#269)."""
    from minions.config.portfolio_per_tenant import manifest_load_error

    broken = manifest_load_error(str(job.tenant_id) if job.tenant_id else None, job.project or "")
    if broken:
        return f"tenant manifest for project {job.project!r} failed to load: {broken}"
    return f"project {job.project!r} not found in tenant manifests"


def _manifest_key(job: Job) -> str:
    if not job.project:
        raise JobFailedError(f"{job.kind.value} job has no project")
    return f"{job.tenant_id}:{job.project}"


def make_planning_handler(
    *,
    run_planning: Callable[[list[str], str], Any],
    pending_proposal: Callable[[UUID, str], int | None],
    already_planned: Callable[[UUID], bool],
    in_flight: Callable[[UUID, str], int | None] | None = None,
    initial_analysis_pending: Callable[[UUID, str], bool] | None = None,
    lock: Callable[[UUID], AbstractContextManager[bool]] | None = None,
) -> Handler:
    """``run_planning(projects, source_job_id)`` returns a WeeklyPlanningReport.

    The pending-proposal guard is check-then-act across a planning run
    that takes minutes, and the dispatcher runs parallel workers by
    design — two planning passes for one tenant could both pass the
    guard and mint two proposals (#399). When ``lock`` is given, the
    whole check-and-plan runs under the tenant's planning lock, the
    same pattern the execute pass uses (A15); a pass that cannot get
    the lock defers instead of planning in parallel.
    """

    def handle(job: Job) -> str | None:
        if lock is None:
            return _plan(job)
        with lock(job.tenant_id) as acquired:
            if not acquired:
                raise JobDeferredError("another planning pass holds this tenant's lock")
            return _plan(job)

    def _plan(job: Job) -> str | None:
        key = _manifest_key(job)
        assert job.project is not None
        sprint = pending_proposal(job.tenant_id, job.project)
        if sprint is not None:
            from minions.scheduled.scheduler import describe_pending

            return f"skipped: proposal pending ({describe_pending(sprint)})"
        if initial_analysis_pending is not None and initial_analysis_pending(
            job.tenant_id, job.project
        ):
            # A stale recurring slot may be claimed before the initial analysis
            # ends. Defer it rather than spending an attempt or running early.
            from minions.scheduled.scheduler import ANALYSIS_WAITING_REASON

            raise JobDeferredError(ANALYSIS_WAITING_REASON)
        busy = in_flight(job.tenant_id, job.project) if in_flight is not None else None
        if busy is not None:
            # #229: planning now would re-propose the work still executing.
            return f"skipped: Sprint {busy} still in flight"
        if already_planned(job.id):
            return "skipped: already planned by an earlier attempt"
        report = run_planning([key], str(job.id))
        outcomes = list(getattr(report, "outcomes", []))
        if not outcomes:
            raise JobFailedError(_manifest_missing(job))
        errors = [o for o in outcomes if o.status == "error"]
        if errors:
            raise JobFailedError("; ".join(o.error or "planning failed" for o in errors))
        o = outcomes[0]
        retry_after = getattr(o, "retry_after", None)
        if retry_after is not None:
            # #543: a dated backoff (the clone-health cooldown) skipped
            # this run. Waiting is not a completed planning pass: defer
            # the same job to the authoritative deadline instead of
            # succeeding, which would let the scheduler push the next
            # run a whole cadence out.
            raise JobDeferredError(o.error or "planning deferred", retry_at=retry_after)
        if o.status == "submitted":
            text = f"submitted proposal {o.decision_id}" if o.decision_id else "submitted"
            # #226: a failed owner notification is part of the outcome, not buried.
            return f"{text}; {o.error}" if o.error else text
        return f"{o.status}: {o.error}" if o.error else o.status

    return handle


def make_scrum_handler(*, run_scrum: Callable[[list[str]], Any]) -> Handler:
    def handle(job: Job) -> str | None:
        report = run_scrum([_manifest_key(job)])
        outcomes = list(getattr(report, "outcomes", []))
        if not outcomes:
            raise JobFailedError(_manifest_missing(job))
        errors = [o for o in outcomes if o.status == "error"]
        if errors:
            raise JobFailedError("; ".join(o.error or "scrum failed" for o in errors))
        return "recorded"

    return handle


def make_execute_handler(
    *,
    tenant_projects: Callable[[UUID], list[str]],
    execute: Callable[[list[str]], Any],
    lock: Callable[[UUID], AbstractContextManager[bool]],
) -> Handler:
    """One tenant's execute pass under the tenant's advisory lock (A15)."""

    def handle(job: Job) -> str | None:
        projects = tenant_projects(job.tenant_id)
        if not projects:
            return "skipped: tenant has no projects"
        with lock(job.tenant_id) as acquired:
            if not acquired:
                raise JobDeferredError("another execute pass holds this tenant's lock")
            report = execute([f"{job.tenant_id}:{p}" for p in projects])
        errored = [o for o in report.outcomes if o.status == "error"]
        if errored:
            # #423: failures are reported per project — one segment per
            # project, with the run's counts — never one concatenated
            # line attributed to every project in the run.
            raise JobFailedError(
                f"execute_approved failed for {len(errored)} project(s) "
                f"(executed {report.executed}, skipped {report.skipped}, "
                f"throttled {report.throttled}): "
                + " | ".join(f"{o.project}: {o.reason or 'engineer run failed'}" for o in errored)
            )
        blocked = [o for o in report.outcomes if getattr(o, "blocked", False)]
        if blocked and report.executed == 0:
            # #410: every task that ran was stopped by a guardrail. That is not
            # a success, and "executed 0, skipped 1" hid it as one.
            # #423: each project's segment carries its own diagnostic
            # (claim, paths, step output); there is no "named claim" the
            # message refers to without naming it.
            raise JobBlockedError(
                "engineer run blocked, no PR opened: "
                + " | ".join(
                    f"{o.project}: {getattr(o, 'diagnostic', None) or o.reason or 'guardrail blocked'}"
                    for o in blocked
                )
                + ". To unblock: fix the claim, path, or step named in each "
                "project's diagnostic above, or re-plan that project."
            )
        summary = (
            f"executed {report.executed}, skipped {report.skipped}, throttled {report.throttled}"
        )
        if blocked:
            summary += (
                f", blocked {len(blocked)} ("
                + " | ".join(f"{o.project}: {o.reason or ''}" for o in blocked)
                + ")"
            )
        # D5: the skip count never stands alone — the reason-code
        # breakdown rides at the end of the summary.
        skip_breakdown = getattr(report, "skip_breakdown", None)
        if callable(skip_breakdown):
            summary += skip_breakdown()
        return summary

    return handle


def make_proposal_check_handler(
    *,
    check: Callable[[UUID], str],
    has_pending: Callable[[UUID], bool] | None = None,
    catch_up: Callable[[UUID], str] | None = None,
) -> Handler:
    """Re-check the tenant's pending sprint proposals (#389). Withdrawals and
    nudges are their own activity events, so a quiet pass records nothing.

    A visit flagged ``knowledge_refresh`` (company-knowledge K-2 task 2) has
    two independent branches. The proposal re-check runs only when the
    tenant has a pending proposal now; the refresh catch-up runs after it, in
    its own error boundary, and never changes the proposal branch's outcome.
    An unflagged visit is handled exactly as before."""

    def handle(job: Job) -> str | None:
        if not job.payload.get("knowledge_refresh") or catch_up is None:
            return check(job.tenant_id)
        parts: list[str] = []
        failure: Exception | None = None
        try:
            if has_pending is None or has_pending(job.tenant_id):
                parts.append(check(job.tenant_id))
        except Exception as e:  # noqa: BLE001 - re-raised after the refresh branch
            failure = e
        try:
            parts.append(catch_up(job.tenant_id))
        except Exception as e:  # noqa: BLE001 - the refresh branch is its own
            parts.append(f"knowledge refresh failed ({type(e).__name__})")
        if failure is not None:
            raise failure
        return "; ".join(p for p in parts if p) or None

    return handle


def make_sprint_close_handler(*, run: Callable[[Job], str]) -> Handler:
    """Run one dedicated close-pass visit (clean-sprint-unblock D-D).

    The job's payload names the decision and the visit (midpoint / end /
    grace). A close failure is the pass's own failure receipt, not a job
    failure: the handler returns the pass's summary line."""

    def handle(job: Job) -> str | None:
        return run(job)

    return handle


def make_pr_sync_handler(*, sync: Callable[[UUID], Any]) -> Handler:
    """Sync the tenant's PR states. Any per-PR error fails the job (#233).

    A sync that silently drops PRs leaves HQ confidently wrong, which is
    worse than a sync that looks broken. The failure is retryable; the
    scheduler queues the next sync regardless, and a clean one clears it.
    """

    def handle(job: Job) -> str | None:
        report = sync(job.tenant_id)
        outcomes = list(getattr(report, "outcomes", []))
        errored = [o for o in outcomes if getattr(o, "error", None)]
        if errored:
            shown = "; ".join(f"{o.pr_url or o.project}: {o.error}" for o in errored[:5])
            more = f" (+{len(errored) - 5} more)" if len(errored) > 5 else ""
            raise JobFailedError(
                f"{len(errored)} of {len(outcomes)} PRs could not be synced: {shown}{more}"
            )
        changed = sum(1 for o in outcomes if getattr(o, "changed", False))
        return f"processed {len(outcomes)} PR sync records (open and closed): {changed} changed"

    return handle


def make_pr_review_handler(*, review: Callable[[UUID], str]) -> Handler:
    """Review the tenant's open PRs and run the gates in shadow mode.

    This handler has no merge path: ``review`` reviews and records ledger
    entries, and merging is a later task that needs a consenting tenant.
    """

    def handle(job: Job) -> str | None:
        return review(job.tenant_id)

    return handle


def make_site_sentry_handler(
    *,
    run: Callable[[UUID, str], str],
    run_deploy: Callable[[UUID, str, str], str] | None = None,
) -> Handler:
    """Probe the tenant project's deployed site, or find its URL first (#262).

    A job whose payload names a ``sha`` came from a deploy (the webhook) and
    runs the per-deploy check instead: up to 3 probes in this one run.

    The worker already holds the tenant's ``tenant_scope``, so samples land
    under the tenant. A down site is a sample and the job succeeds; only an
    infrastructure error (database, manifest) fails it.
    """

    def handle(job: Job) -> str | None:
        if not job.project:
            raise JobFailedError("site_sentry job has no project")
        sha = (job.payload or {}).get("sha")
        if isinstance(sha, str) and sha and run_deploy is not None:
            return run_deploy(job.tenant_id, job.project, sha)
        return run(job.tenant_id, job.project)

    return handle


def make_initiative_handler(*, run: Callable[[UUID, str], str]) -> Handler:
    """Crew initiative for one tenant project (#337): signals, the Manager's
    and PE's triage, then grounded, tiered filing. Spend is capped per run."""

    def handle(job: Job) -> str | None:
        if not job.project:
            raise JobFailedError("initiative job has no project")
        return run(job.tenant_id, job.project)

    return handle


def make_progress_summary_handler(*, run: Callable[[UUID, str], str]) -> Handler:
    """Rewrite one project's "what changed" points after new merges
    (project-direction A2). A failed model call falls back; it never fails."""

    def handle(job: Job) -> str | None:
        if not job.project:
            raise JobFailedError("progress_summary job has no project")
        return run(job.tenant_id, job.project)

    return handle


class KindedJobError(JobFailedError):
    """A failure that names its own kind (run-records D4)."""

    def __init__(self, message: str, kind: FailureKind) -> None:
        super().__init__(message)
        self.kind = kind


class FinalJobError(JobBlockedError):
    """Ends the job now, with its own failure kind: a retry cannot change it."""

    def __init__(self, message: str, kind: FailureKind) -> None:
        super().__init__(message)
        self.kind = kind


def make_dossier_analysis_handler(*, run: Callable[[Job], Any]) -> Handler:
    """Dossier analysis for one project (dossier-at-onboarding D1).

    ``run`` returns an ``AnalysisOutcome``. A drafted dossier or a dry run
    completes the job; machinery trouble retries (the last attempt has already
    queued planning); a grounding failure and a budget stop end it at once.
    Every outcome but a retried one has queued the next steps.
    """

    def handle(job: Job) -> str | None:
        if not job.project:
            raise JobFailedError("dossier_analysis job has no project")
        outcome = run(job)
        line = str(outcome.line())
        if outcome.status in ("drafted", "dry_run"):
            return line
        if outcome.status == "machinery":
            raise KindedJobError(line, "machinery")
        if outcome.status == "budget":
            raise FinalJobError(line, "policy")
        raise FinalJobError(line, "work")

    return handle


def make_po_judgment_handler(*, run: Callable[[UUID, str], str]) -> Handler:
    """The PO's judged meeting on one question (question-deadlines D4).

    A workspace past today's meeting cap defers an hour; a provider outage
    fails the job so it retries with backoff.
    """
    from minions.questions.judgment import WaitForBudgetError

    def handle(job: Job) -> str | None:
        qid = (job.payload or {}).get("question_id")
        if not isinstance(qid, str) or not qid:
            raise JobFailedError("po_judgment job has no question_id")
        try:
            return run(job.tenant_id, qid)
        except WaitForBudgetError as e:
            raise JobDeferredError(str(e), timedelta(hours=1)) from e

    return handle


# ---- database helpers (used by the CLI wiring) ------------------------------------


def pending_sprint_proposal(tenant_id: UUID, project: str) -> int | None:
    """Highest pending sprint proposal number for the project, if any.

    ``project`` is the tenant_projects slug (what jobs carry); decisions
    record the manifest's display name, which can differ, so it is resolved
    first.
    """
    from minions.db.connection import connect
    from minions.scheduled.scheduler import PENDING_PROPOSAL_SQL, PENDING_SPRINT_NUMBER_SQL

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT MAX({PENDING_SPRINT_NUMBER_SQL}) FROM decisions
            WHERE tenant_id = %s AND {PENDING_PROPOSAL_SQL}
              AND project = COALESCE(
                  (SELECT tp.manifest_json->>'name' FROM tenant_projects tp
                   WHERE tp.tenant_id = %s AND tp.project = %s),
                  %s
              )
            """,
            (str(tenant_id), str(tenant_id), project, project),
        )
        row = cur.fetchone()
    return int(row[0]) if row and row[0] is not None else None


def initial_analysis_pending(store: JobStore, tenant_id: UUID, project: str) -> bool:
    """Gate only on an active first analysis, never on a dossier PR decision."""
    from minions.db.connection import connect
    from minions.scheduled.scheduler import EVER_PROPOSED_SQL, finished_initial_analysis

    if (
        store.next_due(tenant_id, JobKind.DOSSIER_ANALYSIS, project) is None
        or finished_initial_analysis(store, tenant_id, project) is not None
    ):
        return False
    with connect() as conn, conn.cursor() as cur:
        name = _display_name(cur, tenant_id, project)
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM decisions WHERE tenant_id = %s AND project = %s AND "
            + EVER_PROPOSED_SQL
            + ")",
            (str(tenant_id), name),
        )
        row = cur.fetchone()
    return not bool(row and row[0])


def _display_name(cur: Any, tenant_id: UUID, project: str) -> str:
    """The manifest display name decisions record for a job's project slug."""
    cur.execute(
        "SELECT COALESCE(manifest_json->>'name', project) FROM tenant_projects "
        "WHERE tenant_id = %s AND project = %s",
        (str(tenant_id), project),
    )
    row = cur.fetchone()
    return str(row[0]) if row else project


def _close_release_flags(tenant_id: UUID, name: str, sprint: int) -> tuple[bool, bool]:
    """(verified terminal release, owner release) for one in-flight
    sprint, from stored records only. Any failure reads as
    (False, False): the pre-existing in-flight block, for this
    project only (PR-C steering: visible + narrow)."""
    try:
        from minions.db.connection import connect

        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM decisions WHERE tenant_id = %s AND project = %s "
                "AND sprint_number = %s AND status IN ('approved', 'executed')",
                (str(tenant_id), name, sprint),
            )
            row = cur.fetchone()
            if row is None:
                return (False, False)
            did = str(row[0])
            cur.execute(
                "SELECT payload FROM sprint_close_terminal WHERE tenant_id = %s "
                "AND project = %s AND decision_id = %s",
                (str(tenant_id), name, did),
            )
            trow = cur.fetchone()
            if trow is None:
                return (False, False)
            import json as _json

            payload = trow[0] if isinstance(trow[0], dict) else _json.loads(trow[0])
            cur.execute(
                "SELECT 1 FROM sprint_audits WHERE tenant_id = %s AND decision_id = %s LIMIT 1",
                (str(tenant_id), did),
            )
            audit = cur.fetchone() is not None
            cur.execute(
                "SELECT outcome, written_ids, reason FROM sprint_close_receipts "
                "WHERE tenant_id = %s "
                "AND project = %s AND decision_id = %s AND phase = 'terminal' "
                "AND stage = 'lead' ORDER BY seq DESC LIMIT 1",
                (str(tenant_id), name, did),
            )
            lrow = cur.fetchone()
            # PR-D3 (a): the lead receipt must LINK its matched lead
            # snapshot id for this decision — outcome alone (a callback
            # success that wrote nothing) never releases planning.
            from minions.scheduled.scheduler import (
                _lead_info_satisfies,
                lead_snapshot_ids_by_sprint,
            )

            # PR-D3b (i): the claimed lead id must RESOLVE in the lead
            # store for this exact scope — prefix shape alone releases
            # nothing (an unreadable store fails closed).
            _lead_ids = lead_snapshot_ids_by_sprint().get((str(tenant_id), name, did), set())
            lead_ok = lrow is not None and _lead_info_satisfies(
                (
                    lrow[0],
                    list(lrow[1]) if isinstance(lrow[1], list) else _json.loads(lrow[1] or "[]"),
                    lrow[2] or "",
                ),
                did,
                known_lead_ids=_lead_ids,
            )
            verified = bool(
                payload.get("kind") == "floor"
                and payload.get("releases_planning") is True
                and audit
                and lead_ok
            )
            if verified:
                return (True, False)
            cur.execute(
                "SELECT tenant_id, project, id, status, payload FROM questions "
                "WHERE tenant_id = %s AND project = %s",
                (str(tenant_id), name),
            )
            from minions.sprint_audit.gate_release import (
                owner_answer_releases,
                release_questions_by_scope,
            )

            questions = release_questions_by_scope(cur.fetchall()).get((str(tenant_id), name), [])
            return (False, owner_answer_releases(questions, did, project=name))
    except Exception:  # noqa: BLE001 - pre-existing behavior on any read failure
        return (False, False)


def in_flight_sprint(tenant_id: UUID, project: str) -> int | None:
    """Highest approved sprint for the project that is still in flight (#229).

    Uses the scheduler's definition, so the two always agree. ``project`` is
    the tenant_projects slug; decisions record the display name.

    PR-C: the raw in-flight fact is fed to the ONE shared predicate
    (``sprint_audit/gate_release.may_plan_next`` — the same function
    the scheduler's ``planning_blocker`` calls). A committed terminal
    receipt, or the owner's release over an unverified close, means
    the sprint no longer blocks planning even if a PR is still open;
    this returns None then. Without a release it returns the sprint
    number exactly as before."""
    from minions.db.connection import connect
    from minions.scheduled.scheduler import IN_FLIGHT_SPRINTS_SQL

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT COALESCE(manifest_json->>'name', project) FROM tenant_projects "
            "WHERE tenant_id = %s AND project = %s",
            (str(tenant_id), project),
        )
        row = cur.fetchone()
        name = row[0] if row else project
        cur.execute(
            "SELECT sprint FROM ("
            + IN_FLIGHT_SPRINTS_SQL.replace(
                "MAX(d.sprint_number)", "MAX(d.sprint_number) AS sprint"
            )
            + ") f WHERE f.tenant_id = %s AND f.project = %s",
            (str(tenant_id), name),
        )
        found = cur.fetchone()
    if not found or found[0] is None:
        return None
    sprint = int(found[0])
    from minions.sprint_audit.gate_release import PlanningFacts, may_plan_next

    verified, owner = _close_release_flags(tenant_id, name, sprint)
    verdict = may_plan_next(
        PlanningFacts(
            tenant_id=str(tenant_id),
            project=name,
            predecessor_sprint=sprint,
            in_flight=True,
            verified_release=verified,
            owner_released=owner,
        )
    )
    return None if verdict.allowed else sprint


def planned_by_job(job_id: UUID) -> bool:
    """Whether a decision already records ``job_id`` as its source (A17)."""
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM decisions WHERE payload->>'source_job_id' = %s LIMIT 1",
            (str(job_id),),
        )
        return cur.fetchone() is not None


@contextmanager
def _tenant_advisory_lock(tenant_id: UUID, kind: str) -> Iterator[bool]:
    """Hold one of the tenant's advisory locks for the duration of the block.

    A *transaction*-scoped advisory lock, held by keeping one transaction open
    for the whole pass. Session-scoped locks are unreliable behind Neon's
    pooled (PgBouncer, transaction-mode) endpoint; a transaction pins its
    connection, so this works with or without the pooler. Yields False when
    another pass already holds the lock.
    """
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        # The pass keeps this transaction open, idle, while the crew works for
        # many minutes. Neon ends a transaction idle for 5 minutes
        # (idle_in_transaction_session_timeout), which released the lock
        # mid-pass and failed the job on exit after the work was done, so
        # every long execute pass ran twice (Dec 25-28). Raise the limit to
        # 2 hours for this one transaction only, so a pass finishes but a hung
        # worker still lets the lock go. It ends with the transaction.
        cur.execute("SELECT set_config('idle_in_transaction_session_timeout', '2h', true)")
        cur.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"{tenant_id}:{kind}",),
        )
        row = cur.fetchone()
        acquired = bool(row and row[0])
        yield acquired
        # Leaving the block ends the transaction, which releases the lock.


@contextmanager
def tenant_execute_lock(tenant_id: UUID) -> Iterator[bool]:
    """Hold the tenant's execute lock for the duration of the block (A15)."""
    with _tenant_advisory_lock(tenant_id, "execute_approved") as acquired:
        yield acquired


@contextmanager
def tenant_planning_lock(tenant_id: UUID) -> Iterator[bool]:
    """Hold the tenant's planning lock for the duration of the block (#399).

    Planning gets its own key, not the execute lock: a planning pass runs
    for minutes and must not block engineer runs, it must only stop a
    second planning pass from passing the pending-proposal guard at the
    same time and minting a duplicate proposal.
    """
    with _tenant_advisory_lock(tenant_id, "weekly_planning") as acquired:
        yield acquired
