"""The launch sprint-close summary (always-busy-crew task 6).

When every task of a launch sprint has landed (merged) or been blocked, the
crew writes one summary into the activity feed: what merged, what slipped and
why, what comes next, and what the crew did without the owner. It is built
from task, PR and ledger facts only; no model writes any of it, and an item
with no recorded reason says so rather than inventing one.

One summary per decision: the run id is stable, so a second sweep finds the
first and writes nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from minions import activity
from minions.activity import ActivityEntry
from minions.launch.mode import LAUNCH_SPRINTS, settings_for

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.task import Task

EVENT = "launch_sprint_closed"
_DONE = "done"
_ENDED = frozenset({"done", "cancelled", "blocked"})


def run_id_for(decision_id: object) -> str:
    return f"sprint-close-{decision_id}"


def is_closable(tasks: Sequence[Task], merged: Callable[[Task], bool | None]) -> bool:
    """Every task is merged, cancelled or blocked (nothing left to wait for)."""
    if not tasks:
        return False
    for t in tasks:
        if t.status in _ENDED:
            continue
        if t.status == "review" and t.pr_number is not None and merged(t) is True:
            continue
        return False
    return True


def _ledger_counts(decision_id: str, ledger: Sequence[ActivityEntry]) -> dict[str, int]:
    out = {"merged": 0, "would_merge": 0}
    for e in ledger:
        if e.event != "autonomous_action" or e.decision_id != decision_id:
            continue
        extra = e.extra or {}
        outcome = extra.get("outcome")
        if outcome == "merge" and not extra.get("shadow"):
            out["merged"] += 1
        elif outcome == "would_merge":
            out["would_merge"] += 1
    return out


def build_summary(
    decision: Decision,
    tasks: Sequence[Task],
    merged: Callable[[Task], bool | None],
    ledger: Sequence[ActivityEntry],
    *,
    extended: bool = False,
) -> dict[str, Any]:
    shipped: list[dict[str, Any]] = []
    slipped: list[dict[str, Any]] = []
    for t in tasks:
        title = t.title
        landed = t.status == _DONE or (
            t.status == "review" and t.pr_number is not None and merged(t) is True
        )
        if landed:
            shipped.append({"title": title, "pr_url": t.pr_url})
        elif t.status == "blocked":
            reason = t.payload.get("blocked_reason") or t.payload.get("merge_blocked_reason")
            slipped.append(
                {
                    "title": title,
                    "reason": str(reason) if reason else "blocked; no reason was recorded",
                }
            )
        else:  # cancelled
            slipped.append({"title": title, "reason": "cancelled"})

    n = decision.sprint_number
    nxt = settings_for(n, extended=extended) if isinstance(n, int) else None
    if nxt is not None:
        next_text = (
            f"Launch sprint {nxt.sprint} of {LAUNCH_SPRINTS} is planned within "
            f"{nxt.planning_gap_hours}h of this sprint's approval."
        )
    else:
        next_text = "Launch is over; the project returns to its normal cadence."

    counts = _ledger_counts(str(decision.id), ledger)
    goal = decision.structured_plan.goal if decision.structured_plan is not None else None
    return {
        "sprint_number": n,
        "goal": goal or None,
        "shipped": shipped,
        "slipped": slipped,
        "next": next_text,
        "without_owner": counts,
        "summary": (
            f"Sprint {n if n is not None else '?'} closed: {len(shipped)} merged, "
            f"{len(slipped)} slipped. {next_text}"
        ),
    }


def already_closed(decision_id: object, ledger: Sequence[ActivityEntry]) -> bool:
    rid = run_id_for(decision_id)
    return any(e.event == EVENT and e.run_id == rid for e in ledger)


def entry_for(
    decision: Decision, payload: dict[str, Any], *, now: datetime | None = None
) -> ActivityEntry:
    return ActivityEntry(
        timestamp=now or datetime.now(tz=UTC),
        event=EVENT,  # type: ignore[arg-type]
        run_id=run_id_for(decision.id),
        crew="launch",
        project=decision.project,
        decision_id=str(decision.id),
        agents=(),
        tenant_id=decision.tenant_id,
        extra=payload,
    )


def close_if_done(
    decision: Decision,
    tasks: Sequence[Task],
    merged: Callable[[Task], bool | None],
    *,
    extended: bool = False,
    write: Callable[[ActivityEntry], None] = activity.append,
    read: Callable[[], list[ActivityEntry]] | None = None,
) -> dict[str, Any] | None:
    """Write the summary once the sprint has ended; None when not ready or already written."""
    if not is_closable(tasks, merged):
        return None
    log = (
        read()
        if read is not None
        else activity.read_events(
            ["autonomous_action", EVENT], project=decision.project, tenant_id=decision.tenant_id
        )
    )
    if already_closed(decision.id, log):
        return None
    payload = build_summary(decision, tasks, merged, log, extended=extended)
    write(entry_for(decision, payload))
    return payload
