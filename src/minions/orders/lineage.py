"""What a new approval does to work already done (throughput-value T-2, #751).

Dot's gate on #773 (item 4): when a plan is approved again, the work of the
earlier approval is reconciled before anything new is authorized, and its
evidence is carried forward only by explicit lineage, never re-derived:

- an order whose slot (the same plan position, so the same order id) holds
  the same approved content is the **same lineage**: its PR, attempts and
  holds carry to the new approval, and it never gets a second
  ``initial_open``;
- an order whose slot holds **changed** content is a new identity. Any live,
  uncertain or opened work of the old content in that slot must be
  reconciled before the replacement may open;
- an order that left the plan is withdrawn, after reconciling any live or
  opened work;
- a new approval never revives anything by itself: the earlier epoch's
  in-flight work is reconciled first, and consent is the new epoch, never a
  matching hash (no resurrection after revoke and re-approve).

Pure: the caller reads the prior orders' states from their receipts under
the same lock that records the new approval. Nothing calls this yet.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from minions.orders.identity import FrozenPlan, OrderIdentity

PriorState = Literal[
    "admitted",
    "attempting",
    "retryable",
    "uncertain",
    "machinery",
    "pr_opened",
    "fulfilled",
    "held_owner",
    "owner_action_required",
    "closed",
]
#: Work that may be running or may have charged without a recorded result.
#: It is reconciled before anything else is authorized in its slot.
LIVE: frozenset[str] = frozenset({"admitted", "attempting", "retryable", "uncertain", "machinery"})
#: A PR exists for it: never opened twice, reconciled before replaced.
OPENED: frozenset[str] = frozenset({"pr_opened", "fulfilled"})
#: Waiting on the owner: an independent hold, never overwritten.
HELD: frozenset[str] = frozenset({"held_owner", "owner_action_required"})

Action = Literal["admit", "carry", "reconcile_first", "replace", "reconcile_then_replace"]
Withdrawal = Literal["withdraw", "reconcile_then_withdraw"]


@dataclass(frozen=True)
class PriorOrder:
    """One order of an earlier approval and where its work stands."""

    identity: OrderIdentity
    #: The approval epoch the work ran under.
    epoch: str
    state: PriorState
    #: Receipt references (``attempt:<id>``, ``owner/repo#12``) to carry.
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class OrderPlan:
    """What the new approval may do with one of its orders."""

    order: OrderIdentity
    action: Action
    #: The prior work of the same lineage whose evidence carries forward.
    carried: tuple[PriorOrder, ...] = ()
    #: The prior work in the same slot to reconcile before this proceeds.
    blocked_by: tuple[PriorOrder, ...] = ()
    #: False once the slot already has a PR for this content.
    may_open: bool = True


@dataclass(frozen=True)
class Reconciliation:
    orders: tuple[OrderPlan, ...]
    #: Prior orders whose slot left the plan.
    withdrawn: tuple[tuple[PriorOrder, Withdrawal], ...]


def _scope(o: OrderIdentity) -> tuple[str, str, int, str, str]:
    return (o.tenant_id, o.project_id, o.generation, o.repo, o.decision_id)


def reconcile(prior: Iterable[PriorOrder], plan: FrozenPlan) -> Reconciliation:
    """How a newly approved plan relates to the earlier approvals' work.

    Every prior order must belong to the plan's own tenant, project,
    generation, repo and decision: a record from anywhere else proves
    nothing here and is refused, never matched by name (Dot, #765)."""
    if not plan.orders:
        raise ValueError("a plan with no orders has nothing to reconcile")
    scope = _scope(plan.orders[0])
    if any(_scope(o) != scope for o in plan.orders):
        raise ValueError("a plan's orders must share one scope")
    by_slot: dict[str, list[PriorOrder]] = {}
    for p in prior:
        if _scope(p.identity) != scope:
            raise ValueError(
                f"prior order {p.identity.order_id} is from another tenant, project, "
                "generation, repo or decision"
            )
        if not p.epoch:
            raise ValueError("prior work needs the epoch it ran under")
        by_slot.setdefault(p.identity.order_id, []).append(p)

    out: list[OrderPlan] = []
    for order in plan.orders:
        slot = by_slot.get(order.order_id, [])
        same = tuple(p for p in slot if p.identity.same_order(order))
        other = tuple(p for p in slot if not p.identity.same_order(order))
        # Old content in the same slot that may still act or already has a PR.
        stale = tuple(p for p in other if p.state in LIVE or p.state in OPENED)
        live_same = tuple(p for p in same if p.state in LIVE)
        has_pr = any(p.state in OPENED for p in same)
        if not slot:
            out.append(OrderPlan(order=order, action="admit"))
        elif same:
            if live_same or stale:
                action: Action = "reconcile_first"
            else:
                action = "carry"
            out.append(
                OrderPlan(
                    order=order,
                    action=action,
                    carried=same,
                    blocked_by=live_same + stale,
                    may_open=not has_pr,
                )
            )
        elif stale:
            out.append(OrderPlan(order=order, action="reconcile_then_replace", blocked_by=stale))
        else:
            # Old content that is closed or waiting on the owner: a new
            # approved revision is a new identity and reopens the slot.
            out.append(OrderPlan(order=order, action="replace"))

    kept = {o.order_id for o in plan.orders}
    withdrawn: list[tuple[PriorOrder, Withdrawal]] = []
    for slot_id, items in sorted(by_slot.items()):
        if slot_id in kept:
            continue
        for p in items:
            busy = p.state in LIVE or p.state in OPENED
            withdrawn.append((p, "reconcile_then_withdraw" if busy else "withdraw"))
    return Reconciliation(orders=tuple(out), withdrawn=tuple(withdrawn))
