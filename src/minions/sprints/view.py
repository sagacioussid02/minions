"""The derived per-project sprint view (PR 5 task 2, gate §1/§4).

Every reader (HQ, scheduler, launch mode) reads THIS shape, computed
from the ``sprints`` table only — never from ``MAX(sprint_number)`` over
decisions, the counter, or job outcomes. "Active sprint" is a set
(nonterminal sprints); the headline is chosen by the approved tie-break
(D5): highest number among ``running``, else ``approved_not_dispatched``,
else ``pending``, else last ``completed``, else ``no_sprint``. A pending
sprint is always surfaced alongside the headline, never hidden behind
it, and never paired with another sprint's goal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from minions.sprints.lifecycle import (
    APPROVED,
    COMPLETED,
    NONTERMINAL_STATES,
    PENDING,
    RUNNING,
    Sprint,
    SprintStore,
)


@dataclass
class ProjectSprintView:
    tenant_id: str | None
    project_key: str
    headline: Sprint | None  # None == no_sprint
    pending: Sprint | None
    nonterminal: list[Sprint] = field(default_factory=list)
    last_closed: Sprint | None = None
    next_boundary_at: datetime | None = None
    source_sprint_ids: list[str] = field(default_factory=list)
    all_sprints: list[Sprint] = field(default_factory=list)

    @property
    def headline_state(self) -> str:
        return self.headline.state if self.headline is not None else "no_sprint"

    @property
    def headline_number(self) -> int | None:
        return self.headline.display_number if self.headline is not None else None

    @property
    def launch_count(self) -> int:
        """Launch eligibility counts approved-or-later sprints from the
        sprint rows (gate §4.5): each counts once; pending/rejected
        never count."""
        return sum(1 for s in self.all_sprints if s.state in (APPROVED, RUNNING, COMPLETED))


def project_sprint_view(
    store: SprintStore, *, tenant_id: str | None, project_key: str
) -> ProjectSprintView:
    sprints = store.list_for_project(tenant_id, project_key)
    nonterminal = [s for s in sprints if s.state in NONTERMINAL_STATES]
    closed = [s for s in sprints if s.state == COMPLETED]
    pending = next((s for s in sprints if s.state == PENDING), None)
    last_closed = closed[-1] if closed else None

    def highest(state: str) -> Sprint | None:
        rows = [s for s in sprints if s.state == state]
        return rows[-1] if rows else None

    headline = highest(RUNNING) or highest(APPROVED) or pending or last_closed
    return ProjectSprintView(
        tenant_id=tenant_id,
        project_key=project_key,
        headline=headline,
        pending=pending,
        nonterminal=nonterminal,
        last_closed=last_closed,
        next_boundary_at=headline.window_end if headline is not None else None,
        source_sprint_ids=[str(s.sprint_id) for s in sprints],
        all_sprints=sprints,
    )


__all__ = ["ProjectSprintView", "project_sprint_view"]
