"""Launch mode: a new project's first three sprints (always-busy-crew task 6).

Derived, never stored: the sprint a project is in is the count of its approved
or executed sprint decisions, so there is nothing to reset and nothing to drift.
Only projects onboarded into launch (``launch_eligible``) can be in it, only
while ``MINIONS_LAUNCH=on``, and never once they have three approved sprints
(four when the owner extends it once). Cadence is computed here and read by the
scheduler; no manifest is rewritten, and normal values return by themselves.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from minions.models.manifest import Manifest

LAUNCH_SPRINTS = 3
FLAG_ENV = "MINIONS_LAUNCH"
_COUNTED_STATUSES = frozenset({"approved", "executed"})


def launch_flag_on(env: Mapping[str, str] | None = None) -> bool:
    """``MINIONS_LAUNCH=on``. Unset or anything else leaves launch mode off."""
    return (env if env is not None else os.environ).get(FLAG_ENV, "").strip().lower() == "on"


@dataclass(frozen=True)
class LaunchSettings:
    """What the upcoming sprint runs with (design section 5)."""

    sprint: int  # the sprint being planned or run: 1, 2, 3 (4 when extended)
    planning_gap_hours: int  # gap before the next planning run
    scrum_hours: int
    max_plan_items: int
    max_open_prs: int
    max_in_flight: int
    lane_floor: int
    initiative_hours: int


def settings_for(counted: int, *, extended: bool = False) -> LaunchSettings | None:
    """Settings for the sprint after ``counted`` approved sprints, or None when
    launch is over. An extension runs one more sprint on sprint 3's settings."""
    limit = LAUNCH_SPRINTS + (1 if extended else 0)
    if counted >= limit:
        return None
    sprint = counted + 1
    return LaunchSettings(
        sprint=sprint,
        # 24h after sprint 1, 48h after sprints 2 and 3. Before sprint 1 the
        # first plan is queued by onboarding, so the gap is not what gates it.
        planning_gap_hours=24 if counted <= 1 else 48,
        scrum_hours=24,
        max_plan_items=12 if sprint == 1 else 10,
        max_open_prs=8,
        max_in_flight=6,
        lane_floor=2,
        initiative_hours=6,
    )


def sprints_counted(decisions: Iterable[Any], project: str, tenant_id: str | None) -> int:
    """Distinct sprint numbers with an approved or executed decision, for one
    project. Rejected decisions, dry runs and dossier merges do not count.

    The same rule as the scheduler's launch query and HQ's launch line (review
    of #602): a sprint split into several decisions is still one sprint."""
    sprints: set[int] = set()
    for d in decisions:
        if d.project != project or d.tenant_id != tenant_id or d.sprint_number is None:
            continue
        if str(getattr(d.status, "value", d.status)) not in _COUNTED_STATUSES:
            continue
        kind = getattr(d, "type", None)
        if str(getattr(kind, "value", kind)) == "dossier_merge":
            continue
        if "[DRY RUN]" in (d.summary or ""):
            continue
        sprints.add(int(d.sprint_number))
    return len(sprints)


def eligible(m: Manifest) -> bool:
    """Could this project be in launch mode at all?"""
    return m.tenant_id is not None and m.launch_eligible and m.launch_mode != "off"


def settings_for_manifest(m: Manifest, decisions: Iterable[Any]) -> LaunchSettings | None:
    if not launch_flag_on() or not eligible(m):
        return None
    counted = sprints_counted(decisions, m.name, m.tenant_id)
    return settings_for(counted, extended=m.launch_extended)


def apply_launch_caps(m: Manifest, s: LaunchSettings | None) -> Manifest:
    """The manifest with launch's raised caps. Caps only go up: a project that
    already allows more keeps its own value."""
    if s is None:
        return m
    return m.model_copy(
        update={
            "flow_control": m.flow_control.model_copy(
                update={"max_open_prs": max(m.flow_control.max_open_prs, s.max_open_prs)}
            ),
            "initiative": m.initiative.model_copy(
                update={
                    "max_in_flight": max(m.initiative.max_in_flight, s.max_in_flight),
                    "lane_floor": max(m.initiative.lane_floor, s.lane_floor),
                }
            ),
        }
    )


def effective_manifest(m: Manifest, store: Any) -> Manifest:
    """``m`` with launch caps if it is in launch. Reads decisions only for
    launch-eligible projects, so every other project costs nothing."""
    if not launch_flag_on() or not eligible(m):
        return m
    try:
        return apply_launch_caps(m, settings_for_manifest(m, store.list_all()))
    except Exception:  # noqa: BLE001 - an unreadable store means normal caps
        return m


def planning_directive(s: LaunchSettings, *, stage: str | None) -> str:
    """Guidance for the planning crew in a launch sprint."""
    lines = [
        f"LAUNCH SPRINT {min(s.sprint, LAUNCH_SPRINTS)} of {LAUNCH_SPRINTS}: this project is new "
        "to the crew and the owner wants a lot of real progress fast. "
        f"Propose up to {s.max_plan_items} concrete items, small enough to land as separate PRs."
    ]
    if stage == "poc_ready":
        lines.append(
            "The repo already runs: spread the items across hardening, security, tests and "
            "enhancements rather than building new foundations."
        )
    elif stage == "fresh":
        lines.append(
            'Order the work in waves and set an integer "wave" on every item: wave 1 is the '
            "foundation (scaffold, run instructions, CI, tests, deploy), wave 2 is the core "
            "flow the owner's brief describes, wave 3 and later is secondary features, docs "
            "and hardening. Cite the brief in the rationale of every item it motivates."
        )
    lines.append(
        'Set "files" on every item to the repo paths it will change: items in the same wave '
        "run in parallel only when their files do not overlap, so name them honestly."
    )
    return " ".join(lines)
