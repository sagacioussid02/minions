"""Budget holds: the reservation a caller makes before a paid call (I-4b, task 5).

A hold is never spend. The cost log stays the only record of money spent;
a hold only reserves headroom so two spenders can't both take it. Every
budget check counts what is left of each live hold on top of the cost log
(:func:`minions.budget_holds.committed.held_usd`).

Rules, kept here so the JSON and Postgres stores apply the same ones:

- a hold names its tenant and project, or it is refused loudly;
- ``open`` and ``unknown`` holds count ``amount - consumed`` (never below 0);
- a cost row written under a hold raises its ``consumed`` in the same write;
- settling releases the rest; an unknown hold keeps counting in full until
  its usage is known or the operator releases it, with a reason;
- holds never expire on their own.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

if TYPE_CHECKING:
    from minions.cost import CostEntry

HoldStatus = Literal["open", "settled", "unknown", "released"]
LIVE: frozenset[str] = frozenset({"open", "unknown"})


class HoldRefusedError(ValueError):
    """A hold that can't be written as asked (missing scope, bad amount, closed)."""


class BudgetExhaustedError(RuntimeError):
    """The headroom can't cover the reservation: a named hold, never spend."""

    def __init__(self, reason: str, *, headroom_usd: float, asked_usd: float) -> None:
        super().__init__(reason)
        self.reason = reason
        self.headroom_usd = headroom_usd
        self.asked_usd = asked_usd


@dataclass(frozen=True)
class Hold:
    id: str
    tenant_id: str
    project: str
    operation: str
    amount_usd: float
    created_at: datetime
    updated_at: datetime
    consumed_usd: float = 0.0
    status: HoldStatus = "open"
    reason: str | None = None
    run_id: str | None = None
    closed_at: datetime | None = None

    @property
    def live(self) -> bool:
        return self.status in LIVE

    @property
    def remaining_usd(self) -> float:
        """What this hold still keeps from the headroom."""
        if not self.live:
            return 0.0
        return max(self.amount_usd - self.consumed_usd, 0.0)

    def age_seconds(self, now: datetime) -> float:
        return max((now - self.created_at).total_seconds(), 0.0)


def check_new(
    tenant_id: str | None, project: str | None, operation: str, amount_usd: float
) -> None:
    """Refuse a hold with no tenant or project, or a non-positive amount."""
    if not tenant_id or not str(tenant_id).strip():
        raise HoldRefusedError("a budget hold needs a tenant")
    try:
        UUID(str(tenant_id))
    except ValueError:
        raise HoldRefusedError(
            f"a budget hold's tenant must be a UUID, got {tenant_id!r}"
        ) from None
    if not project or not project.strip():
        raise HoldRefusedError("a budget hold needs a project")
    if not operation or not operation.strip():
        raise HoldRefusedError("a budget hold needs an operation")
    if not math.isfinite(amount_usd) or amount_usd <= 0:
        raise HoldRefusedError(f"a budget hold needs a positive amount, got {amount_usd!r}")


def consume(hold: Hold, cost_usd: float, *, now: datetime, replaces_usd: float = 0.0) -> Hold:
    """The hold after a cost row of ``cost_usd`` landed under it.

    ``replaces_usd`` is what an earlier row of the same call already consumed
    under this hold and this row supersedes (an estimate replaced by its
    final, :func:`superseded_under`). Only the difference is consumed, so the
    hold's consumption follows the effective ledger (#166): an estimate of 4
    and its final of 4 consume 4, not 8."""
    if not hold.live:
        return hold
    consumed = max(hold.consumed_usd + max(cost_usd, 0.0) - max(replaces_usd, 0.0), 0.0)
    return replace(hold, consumed_usd=consumed, updated_at=now)


def superseded_under(hold: Hold, entry: CostEntry, estimate: CostEntry | None) -> float:
    """What ``entry`` replaces of this hold's consumption: the cost of the
    estimate it supersedes when that estimate is the same call's, under this
    hold. Otherwise 0, and the final is consumed whole.

    "The same call" is exact identity, never a guess: the entry is a final
    naming the estimate by id, both belong to the hold's tenant and project,
    the hold has a run and both rows carry that same run, and the estimate
    was written after the hold opened (so it was consumed by this hold)."""
    if estimate is None or entry.kind != "final" or not entry.supersedes:
        return 0.0
    if estimate.kind != "estimate" or estimate.entry_id != entry.supersedes:
        return 0.0
    if not (
        matches(hold, estimate.tenant_id, estimate.project)
        and matches(hold, entry.tenant_id, entry.project)
    ):
        return 0.0
    if hold.run_id is None or not (estimate.run_id == entry.run_id == hold.run_id):
        return 0.0
    if estimate.timestamp < hold.created_at:
        return 0.0
    return max(estimate.cost_usd, 0.0)


def settle(hold: Hold, *, now: datetime) -> Hold:
    if hold.status == "settled":
        return hold
    if hold.status == "released":
        raise HoldRefusedError("a released hold can't be settled")
    return replace(hold, status="settled", closed_at=now, updated_at=now)


def mark_unknown(hold: Hold, reason: str, *, now: datetime) -> Hold:
    if not reason.strip():
        raise HoldRefusedError("an unknown hold says why")
    if hold.status != "open":
        raise HoldRefusedError(
            f"only an open hold's usage can become unknown, this one is {hold.status}"
        )
    return replace(hold, status="unknown", reason=reason, updated_at=now)


def release(hold: Hold, reason: str, *, now: datetime) -> Hold:
    """The operator's release. The only way an unknown hold stops counting
    without its usage becoming known."""
    if not reason.strip():
        raise HoldRefusedError("a release says why")
    if not hold.live:
        raise HoldRefusedError(f"the hold is already {hold.status}")
    return replace(hold, status="released", reason=reason, closed_at=now, updated_at=now)


def matches(hold: Hold, tenant_id: str | None, project: str | None) -> bool:
    """Whether a cost row with this tenant and project belongs to the hold.

    A row for another project of the same tenant does not consume it: it
    is still spend (the cost log records it as is), it just isn't this
    hold's."""
    return str(tenant_id or "") == hold.tenant_id and (project or "") == hold.project


__all__ = [
    "LIVE",
    "superseded_under",
    "BudgetExhaustedError",
    "Hold",
    "HoldRefusedError",
    "HoldStatus",
    "check_new",
    "consume",
    "mark_unknown",
    "matches",
    "release",
    "settle",
]
