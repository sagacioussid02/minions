"""What a new approval does to work already done (throughput-value T-2, #751).

Dot's gate on #773 (item 4), tightened by Dot on #786 round 1: when a plan is
approved again, the work of earlier approvals is reconciled before anything
new is authorized, and evidence carries forward only by explicit lineage.
This helper is fail-closed:

- **Only a brand-new slot is admissible now.** Every other order needs a
  reconcile step or the owner's answer before any paid start;
  ``admissible_now`` is true only for ``admit`` (and for ``replace``, a new
  identity in a slot whose old work is provably closed with no PR).
- **A PR is terminal proof, whatever the disposition says.** Any prior order
  of the same lineage with an opened PR (``opened_pr``) means no new
  ``initial_open`` ever, even after reconciling. A repair of that PR is a
  separate, legitimate purpose and not decided here.
- A hold (``held_owner``, ``owner_action_required``) is carried and is never
  authorization to pay or reopen the same content.
- Changed content in a slot whose old work is live, uncertain, or has any PR
  evidence is reconciled first, never replaced from its state alone.
- Changed content replaces now only over old work that is **proven
  resolved**: a typed, verified ``resolution`` (never started, or
  reconciled), never the absence of a PR reference (Dot #786 r2 item 2).
  Unproven old work is reconciled first; a withdrawal likewise.
- Unknown states, malformed epochs, PR evidence for another repo, a plan
  with duplicate orders or a plan revision that does not match its orders,
  and records from another scope are all refused. So is contradictory
  evidence: one order and epoch reported twice with a different revision
  or proof, one epoch attesting two approved plans, one
  lineage with two different PRs, or a PR or attempt claimed by two
  lineages (Dot #786 r2 item 1). Identical reports are counted once.

Pure. The future claim reads every durable prior receipt under the same lock
that admits; this helper cannot itself prove a transactional reconcile.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal, get_args
from uuid import UUID

from minions.orders.identity import FrozenPlan, OrderIdentity, approved_revision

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
STATES: frozenset[str] = frozenset(get_args(PriorState))
#: Work that may be running or may have charged without a recorded result.
LIVE: frozenset[str] = frozenset({"admitted", "attempting", "retryable", "uncertain", "machinery"})
#: Waiting on the owner: an independent hold, never overwritten or paid past.
HELD: frozenset[str] = frozenset({"held_owner", "owner_action_required"})

#: A verified, receipt-backed account of old work that did not open a PR:
#: ``never_started`` (no attempt ran) or ``reconciled`` (its attempts were
#: reconciled to a terminal result with no PR). None means unproven.
Resolution = Literal["never_started", "reconciled"]

Action = Literal["admit", "carry", "reconcile_first", "replace", "reconcile_then_replace"]
Withdrawal = Literal["withdraw", "reconcile_then_withdraw"]

_PR = re.compile(r"^([a-z0-9](?:[a-z0-9-]*[a-z0-9])?/[a-z0-9._-]+)#([1-9][0-9]*)$")
_ATTEMPT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


@dataclass(frozen=True)
class PriorOrder:
    """One order of an earlier approval and where its work stands.

    ``opened_pr`` is the receipt-backed proof that an initial open happened
    (``owner/repo#N``), kept apart from the state, which can change."""

    identity: OrderIdentity
    #: The approval epoch the work ran under.
    epoch: str
    state: PriorState
    opened_pr: str | None = None
    attempts: tuple[str, ...] = ()
    resolution: Resolution | None = None

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"unknown prior state {self.state!r}")
        try:
            canonical = str(UUID(self.epoch))
        except (TypeError, ValueError, AttributeError) as e:
            raise ValueError("a prior order needs the UUID epoch it ran under") from e
        if canonical != self.epoch:
            raise ValueError("epoch must be a canonical UUID")
        if self.opened_pr is not None:
            m = _PR.fullmatch(self.opened_pr)
            if m is None or m.group(1) != self.identity.repo:
                raise ValueError("PR evidence must be owner/repo#N for this order's repo")
        if self.state in {"pr_opened", "fulfilled"} and self.opened_pr is None:
            raise ValueError(f"a {self.state} order needs its PR evidence")
        if len(set(self.attempts)) != len(self.attempts) or not all(
            isinstance(a, str) and _ATTEMPT.fullmatch(a) for a in self.attempts
        ):
            raise ValueError("attempt ids must be distinct plain ids")
        if self.state == "owner_action_required" and self.attempts:
            # Decided before any paid call: an attempt contradicts it.
            raise ValueError("owner_action_required work has no paid attempts")
        if self.resolution is not None:
            if self.resolution not in ("never_started", "reconciled"):
                raise ValueError(f"unknown resolution {self.resolution!r}")
            if self.opened_pr is not None or self.state in LIVE:
                raise ValueError("work with a PR or still live is not resolved")
            if self.resolution == "never_started" and self.attempts:
                raise ValueError("work with attempts did not never start")

    @property
    def lineage(self) -> tuple[str, str]:
        return (self.identity.order_id, self.identity.order_revision)

    @property
    def resolved(self) -> bool:
        """Proven to have left nothing behind: no PR, nothing live, and a
        verified resolution."""
        return self.opened_pr is None and self.state not in LIVE and self.resolution is not None


@dataclass(frozen=True)
class OrderPlan:
    """What the new approval may do with one of its orders."""

    order: OrderIdentity
    action: Action
    #: True only when a paid initial open may start now, with nothing to reconcile.
    admissible_now: bool
    #: Whether an initial open may ever start for this identity once the
    #: blockers are reconciled: false as soon as any PR exists for it.
    initial_open_after_reconcile: bool
    #: The prior work of the same lineage whose evidence carries forward.
    carried: tuple[PriorOrder, ...] = ()
    #: The prior work in the same slot to reconcile before this proceeds.
    blocked_by: tuple[PriorOrder, ...] = ()


@dataclass(frozen=True)
class Reconciliation:
    orders: tuple[OrderPlan, ...]
    #: Prior orders whose slot left the plan.
    withdrawn: tuple[tuple[PriorOrder, Withdrawal], ...]


def _scope(o: OrderIdentity) -> tuple[str, str, int, str, str]:
    return (o.tenant_id, o.project_id, o.generation, o.repo, o.decision_id)


def _check_plan(plan: FrozenPlan) -> tuple[str, str, int, str, str]:
    """A complete, consistent plan: one scope, unique orders, and a plan
    revision recomputed from exactly its orders."""
    if not plan.orders:
        raise ValueError("a plan with no orders has nothing to reconcile")
    scope = _scope(plan.orders[0])
    revisions: dict[str, str] = {}
    for o in plan.orders:
        if _scope(o) != scope:
            raise ValueError("a plan's orders must share one scope")
        if o.approved_revision != plan.approved_revision:
            raise ValueError("an order frozen under another plan revision")
        if o.order_id in revisions:
            raise ValueError(f"order {o.order_id} appears twice")
        revisions[o.order_id] = o.order_revision
    if approved_revision(scope[4], revisions) != plan.approved_revision:
        raise ValueError("the plan revision does not match its orders")
    return scope


def _dedupe(prior: Iterable[PriorOrder]) -> list[PriorOrder]:
    """Each (order, epoch) once; contradictory evidence refused."""
    # One report per (order, epoch): an epoch authorized one approved plan,
    # so the same order under one epoch has one revision (Dot #786 r3).
    by_key: dict[tuple[str, str], PriorOrder] = {}
    plan_of_epoch: dict[str, str] = {}
    for p in prior:
        if plan_of_epoch.setdefault(p.epoch, p.identity.approved_revision) != (
            p.identity.approved_revision
        ):
            raise ValueError(f"epoch {p.epoch} attests two different approved plans")
        key = (p.identity.order_id, p.epoch)
        seen = by_key.get(key)
        if seen is not None and seen != p:
            raise ValueError(f"order {p.identity.order_id} reported twice with different evidence")
        by_key[key] = p
    out = list(by_key.values())
    pr_of: dict[tuple[str, str], str] = {}
    owner_of_pr: dict[str, tuple[str, str]] = {}
    owner_of_attempt: dict[str, tuple[str, str]] = {}
    for p in out:
        if p.opened_pr is not None:
            if pr_of.setdefault(p.lineage, p.opened_pr) != p.opened_pr:
                raise ValueError(f"order {p.identity.order_id} claims two different PRs")
            if owner_of_pr.setdefault(p.opened_pr, p.lineage) != p.lineage:
                raise ValueError(f"PR {p.opened_pr} is claimed by two orders")
        for a in p.attempts:
            if owner_of_attempt.setdefault(a, p.lineage) != p.lineage:
                raise ValueError(f"attempt {a} is claimed by two orders")
    return out


def reconcile(prior: Iterable[PriorOrder], plan: FrozenPlan) -> Reconciliation:
    """How a newly approved plan relates to the earlier approvals' work."""
    scope = _check_plan(plan)
    by_slot: dict[str, list[PriorOrder]] = {}
    for p in _dedupe(prior):
        if _scope(p.identity) != scope:
            raise ValueError(
                f"prior order {p.identity.order_id} is from another tenant, project, "
                "generation, repo or decision"
            )
        by_slot.setdefault(p.identity.order_id, []).append(p)

    out: list[OrderPlan] = []
    for order in plan.orders:
        slot = by_slot.get(order.order_id, [])
        same = tuple(p for p in slot if p.identity.same_order(order))
        other = tuple(p for p in slot if not p.identity.same_order(order))
        stale = tuple(p for p in other if not p.resolved)
        opened = any(p.opened_pr is not None for p in same)
        if not slot:
            out.append(OrderPlan(order, "admit", True, True))
        elif same:
            blockers = tuple(p for p in same if p.state in LIVE) + stale
            held = any(p.state in HELD for p in same)
            # Same content again: never admissible now. A clean carry still
            # needs the claim to confirm the carried evidence; a hold stays
            # the owner's; live work is reconciled first.
            out.append(
                OrderPlan(
                    order,
                    "reconcile_first" if blockers or not (opened or held) else "carry",
                    False,
                    not opened,
                    carried=same,
                    blocked_by=blockers,
                )
            )
        elif stale:
            out.append(OrderPlan(order, "reconcile_then_replace", False, True, blocked_by=stale))
        else:
            # Old content proven resolved (verified, no PR, nothing live):
            # a new approved revision is a new identity.
            out.append(OrderPlan(order, "replace", True, True))

    kept = {o.order_id for o in plan.orders}
    withdrawn: list[tuple[PriorOrder, Withdrawal]] = []
    for slot_id, items in sorted(by_slot.items()):
        if slot_id in kept:
            continue
        for p in items:
            withdrawn.append((p, "withdraw" if p.resolved else "reconcile_then_withdraw"))
    return Reconciliation(orders=tuple(out), withdrawn=tuple(withdrawn))
