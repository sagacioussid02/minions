"""Fan-out and the parking lot (openspec war-room-mode D5, D3).

Outside a war room the engineer sweep claims one queued task per approved
sprint per pass, oldest first. While a war room is live on the sprint's
project:

* **Fan-out.** The sweep claims up to ``fanout_cap()`` (default 3) P0/P1
  tasks in one pass, so independent workstreams each get a draft PR instead
  of waiting in one serial queue. Independent means the planned file lists
  share nothing: a task joins the batch only when it and every task already
  in it declared their ``files`` and none overlap. Missing files mean
  "unknown", so that task runs alone, as it would outside a war room.
  Spend caps still apply: each run checks the budget, so the batch is
  capped by their sum, and the open-PR cap is checked again before each run.
* **The parking lot.** P2 tasks planned under the live war room are not
  claimed; they stay queued and run once it ends (the owner sees them
  listed on the Crew page). Work planned before the war room carries on.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from minions.war_room.priority import PRIORITIES, WarRoomPriority

if TYPE_CHECKING:
    from minions.models.task import Task
    from minions.war_room.models import WarRoom

FANOUT_ENV = "MINIONS_WAR_ROOM_FANOUT"
DEFAULT_FANOUT = 3
MAX_FANOUT = 5


def fanout_cap() -> int:
    """How many P0/P1 tasks one sweep may claim per sprint (1..MAX_FANOUT)."""
    raw = os.environ.get(FANOUT_ENV, "").strip()
    try:
        n = int(raw) if raw else DEFAULT_FANOUT
    except ValueError:
        n = DEFAULT_FANOUT
    return max(1, min(n, MAX_FANOUT))


def task_priority(task: Task) -> WarRoomPriority | None:
    """The war-room label stamped on the task at creation, if any."""
    value = task.payload.get("war_room_priority")
    for p in PRIORITIES:
        if value == p:
            return p
    return None


def is_labelled(task: Task) -> bool:
    return task_priority(task) is not None


def is_parked(task: Task, room: WarRoom) -> bool:
    """A P2 task planned under this live war room waits until it ends."""
    return task_priority(task) == "p2" and str(task.payload.get("war_room_id") or "") == str(
        room.id
    )


def normalise_path(path: str) -> str:
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/")


def task_files(task: Task) -> frozenset[str] | None:
    """The repo paths the plan says the task changes; None when not declared."""
    raw = task.payload.get("files")
    if not isinstance(raw, list):
        return None
    files = frozenset(normalise_path(str(f)) for f in raw if str(f).strip())
    files = frozenset(f for f in files if f)
    return files or None


def _overlap(a: str, b: str) -> bool:
    """Same path, or one is a directory that holds the other."""
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def independent(files: Iterable[str], taken: Iterable[str]) -> bool:
    taken_list = list(taken)
    return not any(_overlap(f, t) for f in files for t in taken_list)


def _rank(task: Task) -> tuple[int, object]:
    order = {"p0": 0, "p1": 1}
    p = task_priority(task)
    return (order.get(p, 2) if p is not None else 2, task.created_at)


_GOAL_STOPWORDS = frozenset(
    {"with", "from", "that", "this", "into", "them", "their", "when", "then", "should"}
)


def _words(text: str) -> set[str]:
    import re

    out: set[str] = set()
    for w in re.findall(r"[a-z0-9_]+", text.lower()):
        if len(w) < 4 or w in _GOAL_STOPWORDS:
            continue
        out.add(w[:-1] if w.endswith("s") else w)
    return out


def serves_goal(task: Task, goal: str | None) -> bool:
    """True when the task's title or description shares a word with the
    sprint goal (first-user test M2: the goal is what the sprint is for)."""
    if not goal:
        return False
    return bool(_words(goal) & _words(f"{task.title} {task.description or ''}"))


def pick_tasks(
    queued: Sequence[Task],
    room: WarRoom | None,
    cap: int | None = None,
    *,
    goal: str | None = None,
) -> tuple[list[Task], list[Task]]:
    """``(claims, parked)`` for one approved sprint's queued tasks.

    With no live war room: the oldest task that serves the sprint ``goal``
    (or the oldest task, when none does), nothing parked.
    With one: P2 tasks of this room are parked; the first claim is the
    highest-priority remaining task; more P0/P1 tasks join only when every
    claimed task declared files and none overlap, up to ``cap``.
    """
    if not queued:
        return [], []
    if room is None:
        # The sprint goal's tasks go first. Before (first-user test M2), the
        # oldest task always went first, and refinement creates features
        # first, so the owner's "fix the bug and add CLI tests" sprint
        # opened with the feature the owner had put in the next sprint.
        return [min(queued, key=lambda t: (not serves_goal(t, goal), t.created_at))], []

    cap = fanout_cap() if cap is None else max(1, cap)
    parked = [t for t in queued if is_parked(t, room)]
    eligible = sorted((t for t in queued if not is_parked(t, room)), key=_rank)
    if not eligible:
        return [], parked

    first = eligible[0]
    claims = [first]
    taken = task_files(first)
    if taken is None or task_priority(first) not in ("p0", "p1"):
        return claims, parked
    taken_set = set(taken)
    for t in eligible[1:]:
        if len(claims) >= cap:
            break
        if task_priority(t) not in ("p0", "p1"):
            continue
        files = task_files(t)
        if files is None or not independent(files, taken_set):
            continue
        claims.append(t)
        taken_set |= files
    return claims, parked
