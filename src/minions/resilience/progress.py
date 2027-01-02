"""Why nothing is shipping (team-resilience D2, no_progress classification).

Only complete, fresh reads prove anything. A partial, truncated,
unreadable, inaccessible or unconfigured input, a stale picture, or
delivery facts that were never read make the state unknown: never healthy
and never a crew failure. A verified positive stop (owner pause, budget or
permission stop) still shows.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum

from minions.resilience.picture import ProjectPicture, ReadOutcome

MAX_PICTURE_AGE = timedelta(hours=2)


class ProgressState(StrEnum):
    CREW_FAILURE = "crew_failure"
    WAITING_ON_OWNER = "waiting_on_owner"
    NON_ACTIONABLE = "non_actionable"  # pause, read-only, non-delivery goal
    STOPPED = "stopped"  # budget or permission stop
    VERIFIED_EMPTY = "verified_empty"
    UNKNOWN = "unknown"
    HEALTHY = "healthy"


def classify_progress(p: ProjectPicture, now: datetime) -> tuple[ProgressState, str]:
    """The project's delivery state and a one-line reason."""
    if not p.fresh(now, MAX_PICTURE_AGE):
        return ProgressState.UNKNOWN, "the picture is stale or from the future"
    delivery_known = p.delivery_read is ReadOutcome.COMPLETE
    if delivery_known and (p.owner_paused or p.read_only_onboarding or p.non_delivery_goal):
        return ProgressState.NON_ACTIONABLE, "owner pause, read-only or non-delivery goal"
    if delivery_known and p.budget_or_permission_stop:
        return ProgressState.STOPPED, p.budget_or_permission_stop
    reads = (p.delivery_read, p.attempts_read, p.prs_read)
    if any(r is not ReadOutcome.COMPLETE for r in reads):
        return ProgressState.UNKNOWN, "delivery inputs were not read completely"
    if p.proposal_awaiting_owner and not p.approved_deliverable_due:
        return ProgressState.WAITING_ON_OWNER, "a proposal is waiting for the owner's approval"
    if p.approved_deliverable_due and not p.verified_delivery_in_window:
        if not p.due_items:
            return ProgressState.UNKNOWN, "a deliverable is marked due but names no items"
        return (
            ProgressState.CREW_FAILURE,
            "an approved deliverable is due with no verified delivery",
        )
    if p.runnable_work_verified_empty:
        return ProgressState.VERIFIED_EMPTY, "no runnable work"
    return ProgressState.HEALTHY, "delivering or nothing due"
