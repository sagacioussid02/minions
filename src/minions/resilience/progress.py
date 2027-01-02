"""Why nothing is shipping (team-resilience D2, no_progress classification)."""

from __future__ import annotations

from enum import StrEnum

from minions.resilience.picture import ProjectPicture, ReadOutcome


class ProgressState(StrEnum):
    CREW_FAILURE = "crew_failure"
    WAITING_ON_OWNER = "waiting_on_owner"
    NON_ACTIONABLE = "non_actionable"  # pause, read-only, non-delivery goal
    STOPPED = "stopped"  # budget or permission stop
    VERIFIED_EMPTY = "verified_empty"
    UNKNOWN = "unknown"
    HEALTHY = "healthy"


def classify_progress(p: ProjectPicture) -> tuple[ProgressState, str]:
    """The project's delivery state and a one-line reason."""
    if p.owner_paused or p.read_only_onboarding or p.non_delivery_goal:
        return ProgressState.NON_ACTIONABLE, "owner pause, read-only or non-delivery goal"
    inputs = (p.attempts_read, p.prs_read)
    if any(r in (ReadOutcome.UNREADABLE, ReadOutcome.NO_ACCESS) for r in inputs):
        return ProgressState.UNKNOWN, "delivery inputs could not be read"
    if p.budget_or_permission_stop:
        return ProgressState.STOPPED, p.budget_or_permission_stop
    if p.proposal_awaiting_owner and not p.approved_deliverable_due:
        return ProgressState.WAITING_ON_OWNER, "a proposal is waiting for the owner's approval"
    if p.approved_deliverable_due and not p.verified_delivery_in_window:
        return (
            ProgressState.CREW_FAILURE,
            "an approved deliverable is due with no verified delivery",
        )
    if p.runnable_work_verified_empty:
        return ProgressState.VERIFIED_EMPTY, "no runnable work"
    return ProgressState.HEALTHY, "delivering or nothing due"
