"""A sprint's window, derived from facts that exist (delivery-floor D1).

The ``sprints`` lifecycle table holds window columns but has no production
rows, so a window read from it would never fire. Instead the window is
derived for every sprint from its Decision Record:

- start = the decision's approval/execution timestamp (``resolved_at``,
  which the approval store stamps when a decision is approved or otherwise
  resolved), falling back to ``created_at`` when none is recorded;
- end = start + the project's effective ``planning_cadence_hours``.

The effective cadence resolves through one function: the HQ
project-settings value when one is set (delivery-floor D9, task 8 — read
from the settings record via ``minions.settings.derive``), else the
manifest's ``planning_cadence_hours``, else 168 hours (one week).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.manifest import Manifest
    from minions.settings.model import ProjectSettings

DEFAULT_CADENCE_HOURS = 168


@dataclass(frozen=True)
class SprintWindow:
    """The half-open interval [start, end) a sprint runs in."""

    start: datetime
    end: datetime

    def is_open(self, now: datetime | None = None) -> bool:
        """True while ``now`` (default: the current time) is before the end."""
        return (now or datetime.now(tz=UTC)) < self.end

    def has_ended(self, now: datetime | None = None) -> bool:
        return not self.is_open(now)


def effective_cadence_hours(
    manifest: Manifest | None,
    settings_override: int | None = None,
    settings: ProjectSettings | None = None,
) -> int:
    """The cadence a sprint window uses: settings, else manifest, else 168.

    The settings step is the owner's HQ ``planning_cadence_hours`` (D9):
    pass the project's settings record as ``settings``, or its value as
    ``settings_override``; the record wins when both are given."""
    if settings is not None and settings.planning_cadence_hours is not None:
        return int(settings.planning_cadence_hours)
    if settings_override is not None:
        return int(settings_override)
    value = getattr(manifest, "planning_cadence_hours", None) if manifest is not None else None
    if value:
        return int(value)
    return DEFAULT_CADENCE_HOURS


def sprint_window(decision: Decision, cadence_hours: int) -> SprintWindow:
    """The window of the sprint a decision approved.

    Start is the decision's ``resolved_at`` (its approval/execution stamp),
    or ``created_at`` when no resolution was recorded.
    """
    start = decision.resolved_at or decision.created_at
    return SprintWindow(start=start, end=start + timedelta(hours=cadence_hours))
