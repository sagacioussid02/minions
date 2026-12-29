"""Job queue domain model: statuses, kinds, lifecycle rules and dedupe keys.

Contract: ``openspec/changes/tenant-control-plane/design.md`` (C1, C2). The
lifecycle rules live here as pure functions, so the Postgres store and the
in-memory fake apply exactly the same transitions.

Every component builds dedupe keys through the helpers below and nowhere
else. The web mirrors them in ``web/lib/jobs.ts``, and a test pins the
strings on both sides.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    DEAD = "dead"


# Statuses covered by the partial unique dedupe index (C1, amendment A1).
ACTIVE_STATUSES: tuple[JobStatus, ...] = (JobStatus.PENDING, JobStatus.RUNNING)
TERMINAL_STATUSES: tuple[JobStatus, ...] = (JobStatus.SUCCEEDED, JobStatus.DEAD)


class JobKind(StrEnum):
    WEEKLY_PLANNING = "weekly_planning"
    SCRUM = "scrum"
    EXECUTE_APPROVED = "execute_approved"
    PR_SYNC = "pr_sync"
    # Crew review of a tenant's open PRs, plus the autonomy gates in shadow mode.
    PR_REVIEW = "pr_review"
    # Tenant Site Sentry (#262): probe the project's deployed app, or find its
    # URL first. A down site is a sample, not a job failure.
    SITE_SENTRY = "site_sentry"
    # Question deadlines (D4): the PO's judged meeting on one question the
    # owner left unanswered past its deadline.
    PO_JUDGMENT = "po_judgment"
    # War Room mode (#178 chunk 3): planning queued by a P0/P1 merge or a
    # blocker question while a war room is live. Separate from
    # weekly_planning so the weekly schedule is untouched.
    WAR_ROOM_REPLAN = "war_room_replan"
    # Crew initiative (#337): the Manager and PE triage the project's signals
    # and file what the crew can take on by itself. Daily, opt-in per project.
    INITIATIVE = "initiative"
    # Proposal lifecycle (#389): re-check a tenant's pending sprint proposals,
    # withdraw one the repo no longer supports, nudge the owner when one ages.
    PROPOSAL_CHECK = "proposal_check"
    # Project direction (openspec project-direction): rewrite a project's
    # "what changed" points after new merges, and the crew's direction meeting.
    PROGRESS_SUMMARY = "progress_summary"
    DIRECTION_SESSION = "direction_session"
    # Dossier at onboarding (D1): read the repo, draft and verify the dossier,
    # then queue planning and scrum. Once per project, plus the backstop.
    DOSSIER_ANALYSIS = "dossier_analysis"
    # Dedicated sprint close pass (clean-sprint-unblock D-D): one job per
    # (tenant, project, sprint, visit) at midpoint+margin, window end and
    # window end+grace, scheduled from the window frozen at approval. NOT
    # the pr_review ticker and NOT a section of execute_approved.
    SPRINT_CLOSE = "sprint_close"


RITUAL_KINDS: tuple[JobKind, ...] = (JobKind.WEEKLY_PLANNING, JobKind.SCRUM)

# Retry delays after the 1st, 2nd, 3rd… failed attempt. With the default
# max_attempts=3 only the first two are used, so a broken job is dead after
# about 40 minutes (design C1).
BACKOFF: tuple[timedelta, ...] = (
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
)
DEFAULT_MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=15)
LOST_WORKER_ERROR = "worker lost: no heartbeat for {minutes} minutes"


def _now() -> datetime:
    return datetime.now(tz=UTC)


class Job(BaseModel):
    """One row of the ``jobs`` table (C1)."""

    id: UUID = Field(default_factory=uuid4)
    tenant_id: UUID
    project: str | None = None
    kind: JobKind
    run_at: datetime
    status: JobStatus = JobStatus.PENDING
    attempts: int = 0
    max_attempts: int = Field(default=DEFAULT_MAX_ATTEMPTS, ge=1)
    dedupe_key: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    last_error: str | None = None
    outcome: str | None = None
    claimed_by: str | None = None
    claimed_at: datetime | None = None
    heartbeat_at: datetime | None = None
    created_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None
    # Writer stamps (One Source of Truth PR 1, design D3; migration 0052):
    # which fleet queued this job, from which deployment commit, into
    # which database. Filled by the stores at enqueue; None on rows queued
    # before the stamps existed.
    writer_fleet: str | None = None
    writer_commit: str | None = None
    writer_db: str | None = None

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES


class JobLostError(RuntimeError):
    """A worker tried to finish a job it no longer holds.

    This happens when the job was reaped as stale and possibly reclaimed by
    another worker. The caller must not treat its own result as the job's.
    """


# ---- lifecycle rules (shared by every store) ---------------------------------


def backoff_for(attempts: int) -> timedelta:
    """Delay before the next try, after ``attempts`` failed attempts (≥ 1)."""
    return BACKOFF[min(max(attempts, 1), len(BACKOFF)) - 1]


def is_out_of_attempts(job: Job) -> bool:
    """``attempts`` counts claims, so this is evaluated after a failed run."""
    return job.attempts >= job.max_attempts


# ---- dedupe keys (C1) ------------------------------------------------------


def ritual_key(tenant_id: UUID | str, project: str, kind: JobKind | str) -> str:
    """One active planning/scrum job per tenant project. No period: the
    scheduler is the only producer (A3), so a period would only let
    duplicates through."""
    kind = JobKind(kind)
    if kind not in RITUAL_KINDS:
        raise ValueError(f"{kind} is not a ritual kind")
    return f"{tenant_id}:{project}:{kind.value}"


def execute_key(tenant_id: UUID | str, decision_id: UUID | str) -> str:
    """The execute job an approval inserts; a double-click is a no-op."""
    return f"{tenant_id}:{JobKind.EXECUTE_APPROVED.value}:{decision_id}"


def execute_sweep_key(tenant_id: UUID | str) -> str:
    """The scheduler's hourly safety-net execute pass (A13)."""
    return f"{tenant_id}:{JobKind.EXECUTE_APPROVED.value}:sweep"


def pr_sync_key(tenant_id: UUID | str) -> str:
    return f"{tenant_id}:{JobKind.PR_SYNC.value}"


def proposal_check_key(tenant_id: UUID | str) -> str:
    return f"{tenant_id}:{JobKind.PROPOSAL_CHECK.value}"


def pr_review_key(tenant_id: UUID | str) -> str:
    return f"{tenant_id}:{JobKind.PR_REVIEW.value}"


def site_sentry_key(tenant_id: UUID | str, project: str) -> str:
    """The scheduler's one recurring Sentry job per tenant project (#262)."""
    return f"{tenant_id}:{project}:{JobKind.SITE_SENTRY.value}"


def site_sentry_deploy_key(tenant_id: UUID | str, project: str, sha: str) -> str:
    """One deploy check per deployed commit (#262 D3). The web inserts it
    from the ``deployment_status`` webhook; this pins the same string."""
    return f"site_sentry_deploy:{tenant_id}:{project}:{sha}"


def initiative_key(tenant_id: UUID | str, project: str) -> str:
    """One active initiative run per tenant project (#337)."""
    return f"{tenant_id}:{project}:{JobKind.INITIATIVE.value}"


def dossier_analysis_key(tenant_id: UUID | str, project: str, *, onboarding: bool = False) -> str:
    """One active analysis per tenant project (dossier-at-onboarding D1).
    Onboarding's own key is separate, so a backstop job never swallows the
    one the owner just started."""
    key = f"{tenant_id}:{project}:{JobKind.DOSSIER_ANALYSIS.value}"
    return f"{key}:onboarding" if onboarding else key


def progress_summary_key(tenant_id: UUID | str, project: str) -> str:
    """One active "what changed" rewrite per tenant project (project-direction A2)."""
    return f"{tenant_id}:{project}:{JobKind.PROGRESS_SUMMARY.value}"


def po_judgment_key(tenant_id: UUID | str, question_id: UUID | str, authority: str) -> str:
    """One active meeting per question and authority (question-deadlines D2)."""
    return f"{tenant_id}:{JobKind.PO_JUDGMENT.value}:{question_id}:{authority}"


def sprint_close_key(
    tenant_id: UUID | str, project: str, decision_id: UUID | str, visit: str
) -> str:
    """One active close-pass job per (tenant, project, sprint, visit).

    ``visit`` is one of ``midpoint`` / ``end`` / ``grace`` (the three due
    times D-D1 materializes from the frozen window)."""
    if visit not in ("midpoint", "end", "grace"):
        raise ValueError(f"unknown close visit: {visit!r}")
    return f"{tenant_id}:{project}:{JobKind.SPRINT_CLOSE.value}:{decision_id}:{visit}"


def war_room_replan_key(tenant_id: UUID | str, project: str, now: datetime) -> str:
    """At most one war-room re-plan per project per hour (war-room-mode D4)."""
    return f"{tenant_id}:{project}:{JobKind.WAR_ROOM_REPLAN.value}:{now:%Y%m%d%H}"
