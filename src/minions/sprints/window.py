"""A sprint's window, derived from facts that exist (delivery-floor D1).

The ``sprints`` lifecycle table holds window columns but has no production
rows, so a window read from it would never fire. Instead the window is
derived for every sprint from its Decision Record:

- start = the decision's approval/execution timestamp (``resolved_at``,
  which the approval store stamps when a decision is approved or otherwise
  resolved), falling back to ``created_at`` when none is recorded;
- end = start + the project's effective ``planning_cadence_hours``.

The effective cadence resolves through one function,
:func:`effective_cadence_hours` — THE cadence resolver for a project
(clean-sprint-unblock D-B): the HQ project-settings value when one is
saved (delivery-floor D9, read from the settings record via
``minions.settings.derive``), else the manifest's
``planning_cadence_hours``, else 168 hours (one week). The sprint window
and the scheduler's planning recurrence both take this resolved value
and nothing else, so the two readers can never disagree about a
project's cadence.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from minions.settings.model import CADENCE_MAX_HOURS, CADENCE_MIN_HOURS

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


def _raw_value(source: Any, name: str) -> Any:
    """``source``'s ``name`` field, from a mapping or an object; else None."""
    if source is None:
        return None
    if isinstance(source, Mapping):
        return source.get(name)
    return getattr(source, name, None)


def _valid_cadence(value: Any) -> int | None:
    """``value`` as a cadence in hours, or None when it is not a usable one.

    The canonical bounds are the settings model's (``CADENCE_MIN_HOURS``
    is the 1h planning floor from #686; ``CADENCE_MAX_HOURS`` the 720h
    ceiling): a value inside them is returned as an int, and anything
    else — unset, non-numeric, fractional, or out of range — returns
    None so the resolver falls through to its next source. This never
    raises: a bad stored value must not break scheduling.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        hours = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not CADENCE_MIN_HOURS <= hours <= CADENCE_MAX_HOURS:
        return None
    return hours


def effective_cadence_hours(
    manifest: Manifest | Mapping[str, Any] | None,
    settings_override: Any = None,
    settings: ProjectSettings | Mapping[str, Any] | Any | None = None,
) -> int:
    """The project's planning cadence: saved settings, else manifest, else 168.

    This is the one cadence resolver (clean-sprint-unblock D-B). The
    settings step is the owner's HQ ``planning_cadence_hours`` (D9):
    pass the project's settings record as ``settings``, or its value as
    ``settings_override``; the record wins when both are given. The
    manifest may be a ``Manifest`` or its raw stored mapping (the
    scheduler loader works from ``manifest_json``). A value that is
    unset or invalid at one step falls through to the next, never
    raises, and the final fallback is 168.
    """
    for candidate in (
        _raw_value(settings, "planning_cadence_hours"),
        settings_override,
        _raw_value(manifest, "planning_cadence_hours"),
    ):
        hours = _valid_cadence(candidate)
        if hours is not None:
            return hours
    return DEFAULT_CADENCE_HOURS


def sprint_window(decision: Decision, cadence_hours: int) -> SprintWindow:
    """The window of the sprint a decision approved.

    Start is the decision's ``resolved_at`` (its approval/execution stamp),
    or ``created_at`` when no resolution was recorded.
    """
    start = decision.resolved_at or decision.created_at
    return SprintWindow(start=start, end=start + timedelta(hours=cadence_hours))
