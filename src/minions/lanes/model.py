"""Lane names, the pure mapping onto existing fields, and the sweep record."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

Lane = Literal[
    "feature",
    "bug",
    "review",
    "security",
    "devops",
    "maintainability",
    "infrastructure",
    "incident",
    "enhancement",
]
LANES: tuple[Lane, ...] = (
    "feature",
    "bug",
    "review",
    "security",
    "devops",
    "maintainability",
    "infrastructure",
    "incident",
    "enhancement",
)

# found: signals were collected. nothing_found: swept, no signals. skipped: an
# input was missing, nothing could be swept. error: a collector failed.
SweepOutcome = Literal["found", "nothing_found", "skipped", "error"]

# Which lane each initiative collector sweeps (design section 1). A collector
# that is not here sweeps no lane.
COLLECTOR_LANE: dict[str, Lane] = {
    "health": "incident",
    "ci": "devops",
    "workflows": "devops",
    "dependabot": "infrastructure",
    "hotspots": "maintainability",
    "todo": "maintainability",
    "hygiene": "maintainability",
    "learning": "maintainability",
    "preflight": "bug",
    "docs": "enhancement",
    "security": "security",
}

_TASK_CATEGORY_LANE: dict[str, Lane] = {
    "feature": "feature",
    "bug": "bug",
    "tech_debt": "maintainability",
    "ops": "devops",
    "docs": "enhancement",
}

_ITEM_KIND_LANE: dict[str, Lane] = {
    "feature": "feature",
    "bug": "bug",
    "tech_debt": "maintainability",
    "ops": "devops",
    "docs": "enhancement",
    "chore": "maintainability",
}


def lane_of_task(category: str, owner_role: str | None = None) -> Lane:
    """A task's lane: the security champion's work is security, whatever its category."""
    if owner_role == "security_champion":
        return "security"
    return _TASK_CATEGORY_LANE.get(category, "maintainability")


def lane_of_item(kind: str, source: str | None = None) -> Lane:
    """An initiative item's lane: the collector that found it wins over its kind."""
    if source is not None and source in COLLECTOR_LANE:
        return COLLECTOR_LANE[source]
    return _ITEM_KIND_LANE.get(kind, "maintainability")


class LaneSweep(BaseModel):
    """One look at one lane of one project, and what it found."""

    tenant_id: str
    project: str
    lane: Lane
    swept_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    signals_found: int = Field(default=0, ge=0)
    outcome: SweepOutcome
    detail: str | None = None


def sweeps_from_reports(
    tenant_id: str,
    project: str,
    reports: list[tuple[str, int, str | None, str | None]],
    now: datetime | None = None,
) -> list[LaneSweep]:
    """Turn one collector sweep into one record per lane it covered.

    ``reports`` is ``(collector, signals, skipped, error)`` per collector. A
    lane with several collectors is ``found`` if any found something,
    ``error`` if one failed and none found anything, ``skipped`` if every one
    was skipped, and ``nothing_found`` otherwise.
    """
    by_lane: dict[Lane, list[tuple[str, int, str | None, str | None]]] = {}
    for name, signals, skipped, error in reports:
        lane = COLLECTOR_LANE.get(name)
        if lane is not None:
            by_lane.setdefault(lane, []).append((name, signals, skipped, error))
    at = now or datetime.now(tz=UTC)
    out: list[LaneSweep] = []
    for lane in LANES:
        rows = by_lane.get(lane)
        if not rows:
            continue
        found = sum(r[1] for r in rows)
        errors = [f"{r[0]}: {r[3]}" for r in rows if r[3]]
        skips = [f"{r[0]}: {r[2]}" for r in rows if r[2]]
        outcome: SweepOutcome
        if found:
            outcome = "found"
        elif errors:
            outcome = "error"
        elif len(skips) == len(rows):
            outcome = "skipped"
        else:
            outcome = "nothing_found"
        detail = "; ".join(errors or skips) or None
        out.append(
            LaneSweep(
                tenant_id=tenant_id,
                project=project,
                lane=lane,
                swept_at=at,
                signals_found=found,
                outcome=outcome,
                detail=detail[:300] if detail else None,
            )
        )
    return out
