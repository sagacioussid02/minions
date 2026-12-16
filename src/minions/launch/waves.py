"""Wave execution for launch sprints (always-busy-crew task 6).

A launch plan orders its items in waves (``PlanItem.wave``, copied onto each
task's payload). The engineer sweep then runs one wave at a time: tasks of the
current wave may run in parallel only when their planned files do not overlap
(the same rule the war room uses), and wave N+1 starts once every wave N task
is done, meaning its PR is merged. A sprint whose tasks carry no waves is not
touched: ``gate`` returns None and the sweep behaves as before.

Merge truth comes from the pull request, not from the task row: a task stays
``review`` until someone marks it, so ``merged`` is asked for each reviewed
task and the caller records the ones that turn out merged.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from minions.war_room.fanout import fanout_cap, independent, task_files

if TYPE_CHECKING:
    from minions.models.task import Task

UNWAVED = 99  # tasks with no wave run after every waved task
_TERMINAL = frozenset({"done", "cancelled"})
_IN_FLIGHT = frozenset({"in_progress", "review"})

MergedLookup = Callable[["Task"], bool | None]


def task_wave(task: Task) -> int | None:
    raw = task.payload.get("wave")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return None
    return raw


def has_waves(tasks: Sequence[Task]) -> bool:
    return any(task_wave(t) is not None for t in tasks)


@dataclass
class WaveGate:
    claims: list[Task] = field(default_factory=list)
    merged_now: list[Task] = field(default_factory=list)  # reviewed tasks whose PR has merged
    current_wave: int | None = None
    waiting_on_owner: bool = False  # open PRs of the current wave need a merge
    reason: str | None = None


def _wave_of(task: Task) -> int:
    return task_wave(task) or UNWAVED


def gate(
    tasks: Sequence[Task],
    *,
    merged: MergedLookup,
    cap: int | None = None,
) -> WaveGate | None:
    """Which queued tasks may run now, or None when the sprint has no waves."""
    if not has_waves(tasks):
        return None
    cap = fanout_cap() if cap is None else max(1, cap)
    out = WaveGate()

    open_tasks: list[Task] = []
    for t in tasks:
        if t.status in _TERMINAL:
            continue
        if t.status == "review" and t.pr_number is not None and merged(t) is True:
            out.merged_now.append(t)
            continue
        open_tasks.append(t)
    if not open_tasks:
        return out

    current = min(_wave_of(t) for t in open_tasks)
    out.current_wave = current
    in_wave = [t for t in open_tasks if _wave_of(t) == current]
    queued = sorted((t for t in in_wave if t.status == "queued"), key=lambda t: t.created_at)
    flying = [t for t in in_wave if t.status in _IN_FLIGHT]

    taken: set[str] = set()
    unknown_flying = False
    for t in flying:
        files = task_files(t)
        if files is None:
            unknown_flying = True
        else:
            taken |= files

    # Parallel only when every task in play declared files and none overlap.
    # A task with no declared files runs alone.
    for t in queued:
        if len(out.claims) + len(flying) >= cap:
            break
        files = task_files(t)
        if not out.claims and not flying:
            out.claims.append(t)
            if files is None:
                break
            taken |= files
            continue
        if files is None or unknown_flying or not independent(files, taken):
            continue
        out.claims.append(t)
        taken |= files
    if out.claims:
        return out

    label = "unwaved work" if current == UNWAVED else f"wave {current}"
    in_review = [t for t in flying if t.status == "review"]
    blocked = [t for t in in_wave if t.status in ("blocked", "unassigned")]
    if in_review:
        out.waiting_on_owner = True
        out.reason = (
            f"waiting on {label}: {len(in_review)} PR(s) to merge before the next wave starts"
        )
    elif flying:
        out.reason = f"waiting on {label}: {len(flying)} task(s) running"
    elif blocked:
        out.reason = f"{label} is stuck: {len(blocked)} task(s) blocked or unassigned"
    elif queued:
        out.reason = f"{label}: queued work overlaps files in flight"
    else:
        out.reason = f"waiting on {label}"
    return out
