"""Does the crew have room to take on work by itself? (crew-initiative design §1)

``assess`` is pure: it takes the numbers and returns a verdict with every
reason that applies, so a report can say exactly why a project was skipped.
``gather`` reads those numbers from the stores. Nothing here calls an LLM:
a project with no capacity costs nothing.

A project has capacity when initiative is on, the project isn't paused or in
a live war room, the budget is ``ok``, the crew isn't already at its
in-flight cap or the open-PR cap, and the ready queue is thin.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from minions.lanes.model import LANES

if TYPE_CHECKING:
    from minions.approval.store_factory import DecisionStoreLike
    from minions.crews.engineer_runs_store_factory import EngineerRunStoreLike
    from minions.initiative.store import InitiativeStoreLike
    from minions.models.manifest import Manifest
    from minions.tasks.store_factory import TaskStoreLike
    from minions.war_room.store import WarRoomStoreLike

logger = logging.getLogger(__name__)

KILL_SWITCH_ENV = "MINIONS_INITIATIVE"


def kill_switch_on() -> bool:
    """``MINIONS_INITIATIVE=off`` (or 0/false/no) stops initiative everywhere."""
    return (os.environ.get(KILL_SWITCH_ENV) or "").strip().lower() in {"off", "0", "false", "no"}


def initiative_enabled(manifest: Manifest) -> bool:
    return manifest.initiative.enabled and not kill_switch_on()


@dataclass(frozen=True)
class CapacityInputs:
    enabled: bool = True
    paused_reason: str | None = None
    war_room_outcome: str | None = None
    budget_state: str = "ok"  # "ok" | "warn" | "breach" | "unknown"
    in_flight: int = 0  # initiative items started/pr_open + tasks in progress
    max_in_flight: int = 1
    ready_unclaimed: int = 0  # queued tasks nobody has started
    ready_floor: int = 2
    open_prs: int = 0
    max_open_prs: int = 5
    # Lanes (always-busy-crew): one item per lane at a time, inside the project cap.
    in_flight_by_lane: Mapping[str, int] = field(default_factory=dict)
    max_in_flight_per_lane: int = 1
    ready_by_lane: Mapping[str, int] = field(default_factory=dict)
    lane_floor: int = 1
    # A store that couldn't be read: capacity is refused rather than guessed.
    unreadable: tuple[str, ...] = ()


@dataclass(frozen=True)
class Capacity:
    project: str
    has_capacity: bool
    reasons: tuple[str, ...]
    inputs: CapacityInputs = field(default_factory=CapacityInputs)
    # Per lane: why that lane cannot start another item (project reasons plus
    # the lane's own cap). Empty means the lane has room.
    lane_reasons: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def lane_has_room(self, lane: str) -> bool:
        return self.has_capacity and not self.lane_reasons.get(lane, ())

    def gap_lanes(self, groomable: tuple[str, ...]) -> list[str]:
        """Lanes the groomer may fill: room to start, and fewer ready items
        than the floor. Reading this makes no LLM call."""
        i = self.inputs
        return [
            lane
            for lane in groomable
            if self.lane_has_room(lane) and i.ready_by_lane.get(lane, 0) < i.lane_floor
        ]

    def summary(self) -> str:
        if self.has_capacity:
            i = self.inputs
            return (
                f"free: {i.in_flight}/{i.max_in_flight} in flight, "
                f"{i.ready_unclaimed} ready, {i.open_prs}/{i.max_open_prs} open PRs"
            )
        return "no capacity: " + "; ".join(self.reasons)


def assess(project: str, inputs: CapacityInputs) -> Capacity:
    """The verdict, with every reason that applies (not just the first)."""
    reasons: list[str] = []
    if not inputs.enabled:
        reasons.append("initiative is off")
    if inputs.paused_reason:
        reasons.append(f"paused: {inputs.paused_reason}")
    if inputs.war_room_outcome:
        reasons.append(f"war room live: {inputs.war_room_outcome}")
    if inputs.budget_state != "ok":
        reasons.append(f"budget {inputs.budget_state}")
    if inputs.max_in_flight <= 0 or inputs.in_flight >= inputs.max_in_flight:
        reasons.append(f"{inputs.in_flight} in flight (cap {inputs.max_in_flight})")
    if inputs.ready_unclaimed >= inputs.ready_floor:
        reasons.append(
            f"{inputs.ready_unclaimed} ready item(s) waiting (floor {inputs.ready_floor})"
        )
    if inputs.open_prs >= inputs.max_open_prs:
        reasons.append(f"{inputs.open_prs} open PRs (cap {inputs.max_open_prs})")
    reasons.extend(f"could not read {what}" for what in inputs.unreadable)
    lane_reasons: dict[str, tuple[str, ...]] = {}
    for lane in LANES:
        n = inputs.in_flight_by_lane.get(lane, 0)
        own = (
            (f"{n} in flight in {lane} (cap {inputs.max_in_flight_per_lane})",)
            if inputs.max_in_flight_per_lane <= 0 or n >= inputs.max_in_flight_per_lane
            else ()
        )
        lane_reasons[lane] = own
    return Capacity(
        project=project,
        has_capacity=not reasons,
        reasons=tuple(reasons),
        inputs=inputs,
        lane_reasons=lane_reasons,
    )


def _try(what: str, unreadable: list[str], fn: Callable[[], Any], default: Any) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - a store we can't read means "no capacity", not a crash
        logger.warning("initiative capacity: could not read %s", what, exc_info=True)
        unreadable.append(what)
        return default


def gather(
    manifest: Manifest,
    *,
    initiative_store: InitiativeStoreLike,
    task_store: TaskStoreLike | None = None,
    decision_store: DecisionStoreLike | None = None,
    engineer_runs_store: EngineerRunStoreLike | None = None,
    war_room_store: WarRoomStoreLike | None = None,
    budget_state: Callable[[Manifest], str] | None = None,
) -> Capacity:
    """Read the stores and assess one project. Never raises."""
    from minions.war_room.priority import live_room_for, tenant_for

    if decision_store is not None:
        from minions.launch.mode import effective_manifest

        manifest = effective_manifest(manifest, decision_store)
    cfg = manifest.initiative
    tenant = tenant_for(manifest.tenant_id)
    if tenant is None:
        return Capacity(
            project=manifest.name,
            has_capacity=False,
            reasons=("no tenant to file under (set MINIONS_FOUNDER_TENANT_ID)",),
        )
    enabled = initiative_enabled(manifest)
    unreadable: list[str] = []

    if not enabled:
        # No point reading anything else.
        return assess(manifest.name, CapacityInputs(enabled=False))

    pause = _try(
        "initiative pauses",
        unreadable,
        lambda: initiative_store.paused(tenant, manifest.name),
        None,
    )
    room = live_room_for(manifest.name, manifest.tenant_id, store=war_room_store)

    def _budget() -> str:
        if budget_state is not None:
            return budget_state(manifest)
        from minions.budget import evaluate

        return evaluate(manifest).state

    budget = _try("budget", unreadable, _budget, "unknown")
    items_in_flight = _try(
        "initiative items",
        unreadable,
        lambda: initiative_store.count_in_flight(tenant, manifest.name),
        0,
    )

    from minions.initiative.models import IN_FLIGHT_STATES
    from minions.lanes.model import lane_of_item, lane_of_task

    in_flight_by_lane: dict[str, int] = {}
    ready_by_lane: dict[str, int] = {}

    def bump(d: dict[str, int], lane: str) -> None:
        d[lane] = d.get(lane, 0) + 1

    items = _try(
        "initiative items",
        unreadable,
        lambda: initiative_store.list_for_project(tenant, manifest.name, limit=200),
        [],
    )
    for it in items:
        lane = lane_of_item(it.kind, it.source)
        if it.state in IN_FLIGHT_STATES:
            bump(in_flight_by_lane, lane)
        elif it.state == "proposed" and it.tier != "owner":
            bump(ready_by_lane, lane)

    in_progress = queued = 0
    if task_store is not None:
        mine = _try(
            "tasks",
            unreadable,
            lambda: _tenant_tasks(manifest, tenant, task_store, decision_store),
            [],
        )
        in_progress = sum(1 for t in mine if t.status == "in_progress")
        queued = sum(1 for t in mine if t.status == "queued")
        for t in mine:
            lane = lane_of_task(
                str(getattr(t.category, "value", t.category)) if hasattr(t, "category") else "",
                getattr(t, "owner_role", None),
            )
            if t.status == "in_progress":
                bump(in_flight_by_lane, lane)
            elif t.status == "queued":
                bump(ready_by_lane, lane)

    open_prs = 0
    if engineer_runs_store is not None:
        from minions.crews.flow_control import distinct_open_pr_count

        open_prs = _try(
            "engineer runs",
            unreadable,
            lambda: distinct_open_pr_count(
                project=manifest.name,
                engineer_runs_store=engineer_runs_store,  # type: ignore[arg-type]
                tenant_id=manifest.tenant_id,
            ),
            0,
        )

    return assess(
        manifest.name,
        CapacityInputs(
            enabled=True,
            paused_reason=pause.reason if pause is not None else None,
            war_room_outcome=room.outcome if room is not None else None,
            budget_state=budget,
            in_flight=items_in_flight + in_progress,
            max_in_flight=cfg.max_in_flight,
            ready_unclaimed=queued,
            ready_floor=cfg.ready_floor,
            open_prs=open_prs,
            max_open_prs=manifest.flow_control.max_open_prs,
            in_flight_by_lane=in_flight_by_lane,
            max_in_flight_per_lane=cfg.max_in_flight_per_lane,
            ready_by_lane=ready_by_lane,
            lane_floor=cfg.lane_floor,
            unreadable=tuple(unreadable),
        ),
    )


def _tenant_tasks(
    manifest: Manifest,
    tenant: str,
    task_store: TaskStoreLike,
    decision_store: DecisionStoreLike | None,
) -> list[Any]:
    """The project's tasks that belong to this tenant.

    Tasks don't carry a tenant; their parent decision does. Two tenants can
    pick the same project name, so without a decision store only an
    unambiguous (founder, no tenant) project counts its tasks by name.
    """
    tasks = task_store.list_by_project(manifest.name)
    if decision_store is None:
        return tasks if manifest.tenant_id is None else []
    wanted = {tenant, manifest.tenant_id}
    owner: dict[str, bool] = {}
    mine = []
    for t in tasks:
        key = str(t.decision_id)
        if key not in owner:
            d = decision_store.get(key)
            owner[key] = d is not None and d.tenant_id in wanted
        if owner[key]:
            mine.append(t)
    return mine
