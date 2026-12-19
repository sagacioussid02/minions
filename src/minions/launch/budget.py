"""The launch budget (always-busy-crew task 7).

A project in launch has its own spend limit, ``launch_budget_usd``, separate
from the monthly and sandbox caps. It splits 40% / 30% / 30% across launch
sprints. A sprint may spend its share plus whatever earlier sprints left
unspent, so the limit in force during sprint 2 is 70% of the budget. Reaching
it holds launch spend (``held``) until the owner raises the budget.

Launch spend is the project's lifetime spend, plus spend logged with no
project for the tenant (the same rule the sandbox cap uses). A launch project
is new, so lifetime spend is its launch spend, and counting every row means
unattributed spend can never slip past the limit.

``budget.evaluate`` folds this into the stricter-wins state, so every gate that
already reads the budget (engineer runs, planning, the groomer's capacity,
autonomy gate 9) enforces it with no new call sites.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from minions.launch.mode import LAUNCH_SPRINTS, settings_for_manifest

if TYPE_CHECKING:
    from minions.models.manifest import Manifest

# Working assumption from cost_log (Dec 15, 2026); the first beta cohort's
# launch report fixes the real default.
DEFAULT_LAUNCH_BUDGET_USD = 15.0
SPRINT_SHARES = (0.4, 0.3, 0.3)
WARN_AT = 0.70


def budget_for(m: Manifest) -> float:
    return m.launch_budget_usd if m.launch_budget_usd is not None else DEFAULT_LAUNCH_BUDGET_USD


def cumulative_share(sprint: int) -> float:
    """The share of the budget available through ``sprint`` (an extension
    sprint has the whole of it)."""
    if sprint >= LAUNCH_SPRINTS:
        return 1.0
    return round(sum(SPRINT_SHARES[: max(sprint, 1)]), 6)


@dataclass(frozen=True)
class LaunchBudget:
    budget_usd: float
    spend_usd: float
    sprint: int
    share_limit_usd: float  # what may be spent through this sprint
    fraction: float  # spend / budget
    held: bool  # spend has reached the limit for this sprint
    warn: bool  # spend has reached 70% of the whole budget

    def describe(self) -> str:
        if self.held and self.share_limit_usd < self.budget_usd:
            return (
                f"launch sprint {self.sprint} has used its ${self.share_limit_usd:.2f} "
                f"(${self.spend_usd:.2f} spent of ${self.budget_usd:.2f})"
            )
        if self.held:
            return f"launch budget of ${self.budget_usd:.2f} is used (${self.spend_usd:.2f} spent)"
        return f"launch budget ${self.spend_usd:.2f} of ${self.budget_usd:.2f}"


def compute(budget_usd: float, spend_usd: float, sprint: int) -> LaunchBudget:
    limit = round(budget_usd * cumulative_share(sprint), 6)
    return LaunchBudget(
        budget_usd=budget_usd,
        spend_usd=spend_usd,
        sprint=sprint,
        share_limit_usd=limit,
        fraction=spend_usd / budget_usd if budget_usd > 0 else 0.0,
        held=spend_usd >= limit,
        warn=spend_usd >= WARN_AT * budget_usd,
    )


def launch_spend(m: Manifest, *, cost_log_path: Path | None = None) -> float:
    from minions.cost import cost_by_project, untagged_cost

    spent = cost_by_project(path=cost_log_path, tenant_id=m.tenant_id).get(m.name, 0.0)
    return spent + untagged_cost(path=cost_log_path, tenant_id=m.tenant_id)


def launch_budget_for(
    m: Manifest,
    *,
    cost_log_path: Path | None = None,
    decisions: object | None = None,
    now: datetime | None = None,  # noqa: ARG001 - reserved for a dated window
) -> LaunchBudget | None:
    """The project's launch budget state, or None when it is not in launch.

    ``decisions`` is an iterable of decisions, or None to read them from the
    decision store. A store that cannot be read means "not in launch" here:
    the monthly and sandbox caps still apply.
    """
    from minions.launch.mode import eligible, launch_flag_on

    if not launch_flag_on() or not eligible(m):
        return None
    try:
        if decisions is None:
            from minions.approval.store_factory import make_decision_store

            decisions = make_decision_store(Path("data/local/decisions.json")).list_all()
        settings = settings_for_manifest(m, decisions)  # type: ignore[arg-type]
        if settings is None:
            return None
        return compute(budget_for(m), launch_spend(m, cost_log_path=cost_log_path), settings.sprint)
    except Exception:  # noqa: BLE001
        return None
