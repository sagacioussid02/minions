"""Budget-breach throttle (§6.5).

Reads the cost log written by ``cost.py`` and answers two questions:

  * What is project P's month-to-date cost vs its cap?
  * Should we run a (planning | engineer) action for P right now?

Three states:
  * ``ok``   — < 80% of monthly cap. Run normally.
  * ``warn`` — 80%–99% of monthly cap. Skip non-critical (planning,
                monitoring) sweeps. Still allow engineer execution of
                already-approved decisions, since that's operator-gated work.
  * ``breach`` — ≥ 100% of monthly cap. Refuse all LLM-spending actions.

Notification de-duplication: a tiny JSON file at
``data/local/budget_notifications.json`` records the (project, month, level)
tuples we've already alerted on, so the operator gets exactly one notification
per project per month per state transition.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from minions.cost import cost_by_project, month_to_date_cost, untagged_cost

if TYPE_CHECKING:
    from minions.launch.budget import LaunchBudget
    from minions.models.manifest import Manifest
    from minions.notify.base import Notifier

logger = logging.getLogger(__name__)


WARN_THRESHOLD = 0.80  # 80% of monthly cap
BREACH_THRESHOLD = 1.00  # 100% of monthly cap

State = Literal["ok", "warn", "breach"]


@dataclass(frozen=True)
class BudgetState:
    project: str
    monthly_cap_usd: float
    month_to_date_usd: float
    fraction: float
    state: State
    # Set while the project is in launch mode (always-busy-crew task 7).
    launch: LaunchBudget | None = None
    # Why launch work is paused by the operator's daily cap (task 7b), if it is.
    operator_hold: str | None = None
    # What live budget holds keep from this project's headroom (I-4b task 5).
    # Not spend: month_to_date_usd stays the cost log's figure. The fraction
    # counts both, so one spender can't take headroom another reserved.
    held_usd: float = 0.0

    @property
    def is_throttled(self) -> bool:
        """Pause non-critical work?"""
        return self.state in ("warn", "breach")

    @property
    def is_breached(self) -> bool:
        """Refuse all LLM spend?"""
        return self.state == "breach"

    def describe(self) -> str:
        """Why, in words. A launch limit names itself instead of the monthly cap."""
        if self.operator_hold:
            return self.operator_hold
        if self.launch is not None and (self.launch.held or self.launch.warn):
            return self.launch.describe()
        held = f" + ${self.held_usd:.4f} held for calls in progress" if self.held_usd > 0 else ""
        return (
            f"{self.fraction * 100:.0f}% of ${self.monthly_cap_usd:.2f}/mo "
            f"(${self.month_to_date_usd:.4f}{held})"
        )


def evaluate(
    manifest: Manifest,
    *,
    cost_log_path: Path | None = None,
    now: datetime | None = None,
    decisions: object | None = None,
    holds: object | None = None,
) -> BudgetState:
    """Compute the current budget state for a project.

    When ``manifest.sandbox_budget_usd`` is set (free-tier sandbox tenants),
    also checks lifetime (never-resetting) spend against it and returns
    whichever of {monthly, lifetime} fraction is worse — so a sandbox can't
    be re-farmed by simply waiting for the monthly cap to reset.
    """
    cap = manifest.monthly_budget_usd
    mtd = month_to_date_cost(
        manifest.name, now=now, path=cost_log_path, tenant_id=manifest.tenant_id
    )
    held = _held_usd(manifest, cost_log_path=cost_log_path, holds=holds)
    fraction = ((mtd + held) / cap) if cap > 0 else 0.0

    if manifest.sandbox_budget_usd is not None and manifest.sandbox_budget_usd > 0:
        lifetime = cost_by_project(path=cost_log_path, tenant_id=manifest.tenant_id).get(
            manifest.name, 0.0
        )
        if manifest.tenant_id is not None:
            # Spend logged without a project is still this tenant's, and HQ
            # shows it against the same limit (#166). Count it rather than let
            # it slip past the sandbox cap.
            lifetime += untagged_cost(path=cost_log_path, tenant_id=manifest.tenant_id)
        lifetime_fraction = (lifetime + held) / manifest.sandbox_budget_usd
        fraction = max(fraction, lifetime_fraction)

    # Launch budget: while the project is in launch, the strictest of launch,
    # monthly and sandbox wins. A sprint at its share counts as a breach, which
    # is what stops engineer runs and groomer calls.
    from minions.launch.budget import launch_budget_for

    launch = launch_budget_for(manifest, cost_log_path=cost_log_path, decisions=decisions, now=now)
    operator_hold: str | None = None
    if launch is not None:
        fraction = max(fraction, launch.fraction, 1.0 if launch.held else 0.0)
        # The operator's cohort-wide daily cap pauses launch work only; a
        # project that is not in launch never reaches this line.
        from minions.launch.operator_cap import pause_reason

        operator_hold = pause_reason(now)
        if operator_hold:
            fraction = max(fraction, 1.0)

    if fraction >= BREACH_THRESHOLD:
        state: State = "breach"
    elif fraction >= WARN_THRESHOLD:
        state = "warn"
    else:
        state = "ok"
    return BudgetState(
        project=manifest.name,
        monthly_cap_usd=cap,
        month_to_date_usd=mtd,
        fraction=fraction,
        state=state,
        launch=launch,
        operator_hold=operator_hold,
        held_usd=held,
    )


def _held_usd(manifest: Manifest, *, cost_log_path: Path | None, holds: object | None) -> float:
    """What live budget holds keep from ``manifest``'s headroom.

    The shared rule (:mod:`minions.budget_holds.committed`). A hold always
    names a tenant, so a project with none has no holds. A caller that pins
    a cost-log file (tests) sees holds only when it passes a store."""
    if manifest.tenant_id is None:
        return 0.0
    from minions.budget_holds.committed import held_usd

    store: Any = holds
    if store is None:
        if cost_log_path is not None:
            return 0.0
        from minions.budget_holds.store_factory import make_hold_store

        store = make_hold_store()
    return held_usd(store.live(tenant_id=str(manifest.tenant_id), project=manifest.name))


# ---------------------------------------------------------------------------
# Notification de-dup.
# ---------------------------------------------------------------------------


def _read_notifications(path: Path) -> dict[str, list[str]]:
    """Map of "YYYY-MM" → list of "project:state" already notified."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): list(v) for k, v in data.items()}


def _write_notifications(path: Path, data: dict[str, list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def _month_key(now: datetime) -> str:
    return now.strftime("%Y-%m")


def maybe_notify(
    state: BudgetState,
    *,
    notifier: Notifier,
    notifications_path: Path,
    now: datetime | None = None,
) -> bool:
    """Send a one-shot text notification if we haven't already this month.

    Returns True if a notification was sent.
    """
    if state.state == "ok":
        return False
    now = now or datetime.now(tz=UTC)
    month = _month_key(now)
    key = f"{state.project}:{state.state}"
    seen = _read_notifications(notifications_path)
    if key in seen.get(month, []):
        return False

    subject = (
        f"[minions/budget] {state.state.upper()}: {state.project} "
        f"at {state.fraction * 100:.0f}% of monthly cap"
    )
    body = (
        f"{state.project} has used ${state.month_to_date_usd:.4f} of its "
        f"${state.monthly_cap_usd:.2f} monthly cap "
        f"({state.fraction * 100:.1f}%).\n\n"
        + (
            "The project will be SKIPPED in non-critical scheduled sweeps "
            "(planning, monitoring) for the rest of this month.\n\n"
            "Engineer crew runs against ALREADY-APPROVED decisions are "
            "still permitted (until 100%)."
            if state.state == "warn"
            else "ALL LLM-spending actions for this project are now refused "
            "for the rest of this month. To raise the cap, edit "
            f"projects/{state.project}.yaml monthly_budget_usd, then re-run."
        )
    )
    try:
        notifier.notify_text(subject=subject, body=body)
    except Exception as e:  # noqa: BLE001 — notification failure must not crash flow
        logger.warning("budget notification failed: %s", e)
        return False

    seen.setdefault(month, []).append(key)
    _write_notifications(notifications_path, seen)
    return True


# ---------------------------------------------------------------------------
# Decision helpers.
# ---------------------------------------------------------------------------


class BudgetBreachError(RuntimeError):
    """Raised when the engineer crew is asked to run for a breached project."""

    def __init__(self, state: BudgetState) -> None:
        if state.operator_hold:
            msg = (
                f"{state.project}: launch work is paused because {state.operator_hold}. "
                "It resumes at the next UTC day or when the operator raises the cap."
            )
        elif state.launch is not None and state.launch.held:
            msg = (
                f"{state.project}: {state.launch.describe()}. Launch spend holds until "
                "the owner raises the launch budget."
            )
        else:
            msg = (
                f"{state.project} has breached its ${state.monthly_cap_usd:.2f}/mo cap "
                f"(${state.month_to_date_usd:.4f} = {state.fraction * 100:.1f}%)."
            )
        super().__init__(msg)
        self.state = state


def assert_can_run_engineer(state: BudgetState) -> None:
    """Raise BudgetBreachError if the project is fully breached."""
    if state.is_breached:
        raise BudgetBreachError(state)
