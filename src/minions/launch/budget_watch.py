"""Tells the owner about the launch budget, once (always-busy-crew task 7).

Three feed events, all derived from the same numbers the budget gate uses:

* ``launch_budget_warning``: spend reached 70% of the launch budget. Once per
  budget value, so raising the budget re-arms it and nothing repeats.
* ``launch_budget_hold`` with ``held: true``: a sprint reached its share and
  launch spend stopped. It carries the question the owner is being asked.
* ``launch_budget_hold`` with ``held: false``: the hold lifted (the budget was
  raised, or the next sprint's share opened). Written only after a hold.

Holds are written on change only, found by reading this project's earlier hold
events, so a sweep that runs every few minutes writes nothing new.

The owner reads these in the feed. This does not email them: the notifier is
not proven for tenants yet, and nothing here claims they were emailed.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from minions import activity
from minions.activity import ActivityEntry
from minions.launch.budget import LaunchBudget, launch_budget_for

if TYPE_CHECKING:
    from minions.models.manifest import Manifest

WARNING = "launch_budget_warning"
HOLD = "launch_budget_hold"
RAISED = "launch_budget_raised"


def _entry(
    m: Manifest, event: str, run_id: str, extra: dict[str, Any], now: datetime
) -> ActivityEntry:
    return ActivityEntry(
        timestamp=now,
        event=event,  # type: ignore[arg-type]
        run_id=run_id,
        crew="launch",
        project=m.name,
        decision_id="",
        agents=(),
        tenant_id=m.tenant_id,
        extra=extra,
    )


def _question(lb: LaunchBudget) -> str:
    if lb.share_limit_usd < lb.budget_usd:
        return (
            f"Sprint {lb.sprint} has used its ${lb.share_limit_usd:.2f}. "
            "Raise the launch budget, or let it wait?"
        )
    return f"The ${lb.budget_usd:.2f} launch budget is used. Raise it, or let it wait?"


def _last_held(events: Sequence[ActivityEntry]) -> bool:
    holds = sorted((e for e in events if e.event == HOLD), key=lambda e: e.timestamp)
    return bool(holds and (holds[-1].extra or {}).get("held"))


def watch(
    m: Manifest,
    *,
    decisions: object | None = None,
    cost_log_path: Path | None = None,
    now: datetime | None = None,
    read: Callable[[], list[ActivityEntry]] | None = None,
    write: Callable[[ActivityEntry], None] = activity.append,
) -> list[ActivityEntry]:
    """Write whichever budget events are due for one project; return them."""
    lb = launch_budget_for(m, cost_log_path=cost_log_path, decisions=decisions)
    if lb is None:
        return []
    now = now or datetime.now(tz=UTC)
    events = (
        read()
        if read is not None
        else activity.read_events([WARNING, HOLD], project=m.name, tenant_id=m.tenant_id)
    )
    out: list[ActivityEntry] = []
    key = f"{m.tenant_id}-{m.name}"

    if lb.warn:
        rid = f"launch-budget-warn-{key}-{lb.budget_usd:.2f}"
        if not any(e.event == WARNING and e.run_id == rid for e in events):
            out.append(
                _entry(
                    m,
                    WARNING,
                    rid,
                    {
                        "spent_usd": round(lb.spend_usd, 4),
                        "budget_usd": lb.budget_usd,
                        "summary": (
                            f"Launch spend is ${lb.spend_usd:.2f} of the "
                            f"${lb.budget_usd:.2f} launch budget (70% reached)."
                        ),
                    },
                    now,
                )
            )

    was_held = _last_held(events)
    if lb.held != was_held and (lb.held or was_held):
        extra: dict[str, Any] = {
            "held": lb.held,
            "sprint": lb.sprint,
            "spent_usd": round(lb.spend_usd, 4),
            "share_limit_usd": lb.share_limit_usd,
            "budget_usd": lb.budget_usd,
        }
        if lb.held:
            extra["question"] = _question(lb)
            extra["summary"] = f"Launch spend is on hold: {_question(lb)}"
        else:
            extra["summary"] = "Launch spend resumed."
        out.append(
            _entry(
                m, HOLD, f"launch-budget-hold-{key}-{int(now.timestamp())}-{lb.held}", extra, now
            )
        )

    for e in out:
        write(e)
    return out
