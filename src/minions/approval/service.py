"""High-level approval service used by the CLI and crews.

The cross-process flow is intentionally simple: the planner persists the
Decision and notifies; later, the operator's ``decisions approve/reject``
command updates the store directly. The LangGraph graph in
:mod:`minions.approval.graph` represents the same flow as a durable
in-process state machine and is invoked by long-running orchestrator
processes.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from minions.approval.store import DecisionStore
from minions.models.decision import Decision, DecisionStatus
from minions.notify.base import Notifier

if TYPE_CHECKING:
    from minions.tasks.store_factory import TaskStoreLike


DEFAULT_TIMEOUT_HOURS = 72
# Seconds to wait before each retry of a failed approval notification. The
# failures seen in production were transient (a database connection reaped
# while resolving the recipient), so a short retry usually succeeds (#226).
NOTIFY_RETRY_DELAYS: tuple[float, ...] = (2.0, 10.0)

logger = logging.getLogger(__name__)


class NotificationError(RuntimeError):
    """The Decision was saved as pending, but its owner was never notified.

    Callers must not treat this as "the proposal failed": the proposal exists
    and is waiting. They must make the notification failure visible.
    """

    def __init__(self, decision: Decision, cause: BaseException) -> None:
        super().__init__(
            f"Decision {decision.id} was saved as pending, but notification failed: {cause}"
        )
        self.decision = decision
        self.cause = cause


def submit_for_approval(
    decision: Decision,
    *,
    store: DecisionStore,
    notifier: Notifier,
    retry_delays: tuple[float, ...] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Decision:
    """Persist a Decision as PENDING and notify the operator.

    No-ops for the actual gate are intentional here — the gate lives in the
    operator's response (CLI or magic-link click), which arrives later.

    A failed notification is retried (``retry_delays``, default
    ``NOTIFY_RETRY_DELAYS``). If it still fails,
    the failure is stored on the Decision (``notification_error``) and
    ``NotificationError`` is raised. The Decision stays saved and pending
    either way.
    """
    decision.status = DecisionStatus.PENDING
    store.save(decision)
    delays = NOTIFY_RETRY_DELAYS if retry_delays is None else retry_delays
    pause = sleep or time.sleep
    last: BaseException | None = None
    for delay in (0.0, *delays):
        if delay:
            pause(delay)
        try:
            notifier.notify_approval_request(decision)
            return decision
        except Exception as exc:  # noqa: BLE001 — retried, then reported
            last = exc
            logger.warning("approval notification for %s failed: %s", decision.id, exc)
    assert last is not None
    # Record it on the Decision so HQ can say "the owner wasn't told" (#226).
    # Best effort: the proposal itself is already saved.
    try:
        decision.notification_error = f"{type(last).__name__}: {last}"[:500]
        store.save(decision)
    except Exception:  # noqa: BLE001
        logger.warning("could not record the notification failure on %s", decision.id)
    raise NotificationError(decision, last) from last


def resolve(
    decision_id: UUID | str,
    *,
    store: DecisionStore,
    notifier: Notifier,
    action: str,
    reason: str | None = None,
    task_store: TaskStoreLike | None = None,
) -> Decision:
    """Resolve a pending Decision.

    ``action`` is ``"approve"`` or ``"reject"``. The store is updated and
    the notifier is informed (proposing agent / audit log).
    """
    if action not in {"approve", "reject"}:
        raise ValueError(f"action must be 'approve' or 'reject', got {action!r}")
    new_status = DecisionStatus.APPROVED if action == "approve" else DecisionStatus.REJECTED
    decision = store.update_status(decision_id, new_status, reason=reason)
    if new_status is DecisionStatus.REJECTED and task_store is not None:
        for task in task_store.list_by_decision(decision_id):
            if task.status not in {"done", "cancelled"}:
                task_store.update_status(task.id, "cancelled")
    notifier.notify_decision_resolved(decision)
    return decision


def default_yes_waiting(
    decision: Decision, initiative_on: Callable[[Decision], bool] | None = None
) -> bool:
    """A crew-initiative ``default_yes`` decision that goes ahead on silence.

    While initiative is on for its project, it is never auto-rejected: it
    proceeds at ``proceed_after`` instead. ``MINIONS_INITIATIVE=off`` (or the
    project switching initiative off) makes it an ordinary decision again.
    """
    from minions.initiative.capacity import kill_switch_on

    if decision.initiative_tier != "default_yes" or decision.proceed_after is None:
        return False
    if kill_switch_on():
        return False
    return initiative_on(decision) if initiative_on is not None else True


def proceed_default_yes(
    *,
    store: DecisionStore,
    notifier: Notifier,
    now: datetime | None = None,
    initiative_on: Callable[[Decision], bool] | None = None,
    on_proceed: Callable[[Decision], None] | None = None,
) -> list[Decision]:
    """Approve the low-risk initiative decisions whose owner didn't answer in time."""
    from minions.initiative.filing import DEFAULT_YES_REASON

    now = now or datetime.now(tz=UTC)
    proceeded: list[Decision] = []
    for d in store.list_by_status(DecisionStatus.PENDING):
        if not default_yes_waiting(d, initiative_on):
            continue
        assert d.proceed_after is not None
        if now < d.proceed_after:
            continue
        hours = (d.proceed_after - d.created_at).total_seconds() / 3600
        resolved = resolve(
            d.id,
            store=store,
            notifier=notifier,
            action="approve",
            reason=DEFAULT_YES_REASON.format(hours=f"{hours:g}"),
        )
        if on_proceed is not None:
            try:
                on_proceed(resolved)
            except Exception:  # noqa: BLE001 - bookkeeping must not undo the approval
                logger.warning("initiative: could not record that %s went ahead", d.id)
        proceeded.append(resolved)
    return proceeded


def sweep_timeouts(
    *,
    store: DecisionStore,
    notifier: Notifier,
    ttl_hours: float = DEFAULT_TIMEOUT_HOURS,
    now: datetime | None = None,
    initiative_on: Callable[[Decision], bool] | None = None,
) -> list[Decision]:
    """Auto-reject pending decisions older than ``ttl_hours``.

    Crew-initiative ``default_yes`` decisions are skipped while initiative is
    on for their project: ``proceed_default_yes`` approves them instead.

    Default 72h matches the magic-link token TTL — once the link expires,
    the decision is no longer actionable from email anyway, so we close it
    out and surface a clean queue. The auto-rejected decision still flows
    through the standard ``resolve`` path so the notifier sees it and the
    audit log is consistent.

    Returns the list of decisions that were timed out (empty if none).
    """
    now = now or datetime.now(tz=UTC)
    cutoff = now - timedelta(hours=ttl_hours)
    timed_out: list[Decision] = []
    for d in store.list_by_status(DecisionStatus.PENDING):
        if default_yes_waiting(d, initiative_on):
            continue
        if d.created_at <= cutoff:
            resolved = resolve(
                d.id,
                store=store,
                notifier=notifier,
                action="reject",
                reason=f"timeout (no operator response in {ttl_hours:g}h)",
            )
            timed_out.append(resolved)
    return timed_out
