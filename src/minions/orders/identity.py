"""The frozen order identity (throughput-value T-2, #751).

An **order** is one task of an approved sprint plan: one deliverable the crew
works toward a PR. Its **identity** is frozen when the plan is approved and is
the key every later step is bound to (the claim, each attempt, its receipts
and any hold):

    tenant, project (canonical id), generation, repository, decision,
    approved plan revision, order id, order revision

The disposition, its reason and the attempt are never part of it, so learning
why an attempt failed never changes which order it was.

**Revisions are content digests, not clocks or labels.** An order's revision
is the SHA-256 of its approved content: the category, title, description,
acceptance criteria and the planned scope the crew is held to (files, work
order, KPI and parent plan item). Bookkeeping that changes as the work moves
(status, owner, PR, timestamps, block and replan notes, effort) is not
content. The plan's revision is the SHA-256 of the decision and the sorted
(order id, order revision) pairs. So the same approved content always gives
the same identity, and any change to what an order promises gives a new one.

That is what lets a visit refuse work it was never approved for. ``drift``
compares the identities frozen at approval with the orders as they read now:
an order whose content changed since approval (a quietly retitled or
re-scoped task, like go-tally #3) is ``revised``, not the same order, and
holds no claim or receipt of the one that was approved.

Nothing here reads or writes a store; this module only computes. Freezing at
approval and the claim come in later T-2 steps.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator

from minions.models.task import Task
from minions.stage_receipts.model import canonical_id

#: Payload keys that are part of what the order promises. Anything else in a
#: task's payload is bookkeeping and never part of the revision.
APPROVED_PAYLOAD_KEYS: tuple[str, ...] = ("files", "work_order", "kpi", "parent_plan_item")
#: Payload keys that are the approved schedule: the wave gates when the order
#: may start (``launch.waves``) and the war-room label orders the fan-out.
#: Changing either changes what was approved, so both are in the revision
#: (Dot, #773 item 2).
APPROVED_SCHEDULE_KEYS: tuple[str, ...] = ("wave", "war_room_priority", "war_room_id")

#: Bumped whenever what counts as content changes, so an old digest is never
#: compared with a new one as if they meant the same thing.
CONTENT_VERSION = 1

_REPO = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?/[a-z0-9._-]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode()).hexdigest()


def _text(v: str | None) -> str:
    """One spelling for approved text: line endings unified, outer
    whitespace dropped. Inner wording is kept exactly."""
    return (v or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def order_content(task: Task) -> dict[str, Any]:
    """The approved content of one order: what it promises, nothing else."""
    payload = task.payload or {}
    return {
        "v": CONTENT_VERSION,
        "category": task.category,
        "title": _text(task.title),
        "description": _text(task.description),
        "acceptance_criteria": _text(task.acceptance_criteria),
        "scope": {k: payload[k] for k in APPROVED_PAYLOAD_KEYS if k in payload},
        "schedule": {k: payload[k] for k in APPROVED_SCHEDULE_KEYS if k in payload},
    }


def order_revision(task: Task) -> str:
    """The order's revision: the digest of its approved content."""
    return _sha256(order_content(task))


def approved_revision(decision_id: str, revisions: Mapping[str, str]) -> str:
    """The plan's revision: the decision and every order's revision.

    Every order revision must be a computed SHA-256, and an order id may
    appear once in any spelling (Dot, #773 round 2 item 3)."""
    seen: dict[str, str] = {}
    for k, v in revisions.items():
        if not isinstance(v, str) or not _SHA256.fullmatch(v):
            raise ValueError("an order revision must be a lower-case SHA-256 digest")
        order = canonical_id(k)
        if order in seen:
            raise ValueError(f"order {order} appears twice")
        seen[order] = v
    if not seen:
        raise ValueError("a plan with no orders has no revision")
    pairs = sorted(seen.items())
    return _sha256(
        {"v": CONTENT_VERSION, "decision_id": canonical_id(decision_id), "orders": pairs}
    )


class OrderIdentity(BaseModel):
    """One order's frozen identity. Every field is required."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    #: The project's canonical id (``tenant_projects.project_id``), never the name.
    project_id: str
    generation: int
    repo: str
    decision_id: str
    approved_revision: str
    order_id: str
    order_revision: str

    @field_validator("tenant_id", "project_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        return str(UUID(v.strip()))

    @field_validator("decision_id", "order_id")
    @classmethod
    def _ids(cls, v: str) -> str:
        return canonical_id(v)

    @field_validator("approved_revision", "order_revision")
    @classmethod
    def _revision(cls, v: str) -> str:
        """A revision is exactly a computed SHA-256: never a placeholder
        such as ``unknown`` (Dot, #773 item 3)."""
        if not isinstance(v, str) or not _SHA256.fullmatch(v):
            raise ValueError("a revision must be a lower-case SHA-256 digest")
        return v

    @field_validator("repo")
    @classmethod
    def _repo(cls, v: str) -> str:
        out = v.strip().lower().removesuffix(".git")
        if not _REPO.fullmatch(out):
            raise ValueError(f"not an owner/repo: {v!r}")
        return out

    @field_validator("generation", mode="before")
    @classmethod
    def _generation(cls, v: object) -> int:
        """A strict positive integer: ``True`` is not generation 1."""
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("generation must be an integer")
        if v < 1:
            raise ValueError("generation starts at 1")
        return v

    def key(self) -> dict[str, object]:
        """The identity as data, ready for canonical JSON."""
        return {"v": 1, **self.model_dump()}

    @property
    def digest(self) -> str:
        """A stable fingerprint of the whole identity."""
        return _sha256(self.key())

    def same_order(self, other: OrderIdentity) -> bool:
        """The same order with the same approved content, whatever the
        plan's revision. A plan re-approved with another order added keeps
        this order's own work (its PR, its receipts) as this order's; a
        changed order never does."""
        mine = self.key() | {"approved_revision": None}
        return mine == (other.key() | {"approved_revision": None})


@dataclass(frozen=True)
class FrozenPlan:
    """The identities of one approved plan, as frozen at approval."""

    approved_revision: str
    orders: tuple[OrderIdentity, ...]

    def by_order(self) -> dict[str, OrderIdentity]:
        return {o.order_id: o for o in self.orders}


def freeze(
    tasks: Iterable[Task],
    *,
    tenant_id: str,
    project_id: str,
    generation: int,
    repo: str,
    decision_id: str,
) -> FrozenPlan:
    """Every order of one approved plan, frozen. Only the plan's own tasks
    count: a task of another decision is refused, never silently joined."""
    decision = canonical_id(decision_id)
    revisions: dict[str, str] = {}
    for task in tasks:
        if canonical_id(str(task.decision_id)) != decision:
            raise ValueError(f"task {task.id} belongs to another decision")
        order = canonical_id(str(task.id))
        if order in revisions:
            raise ValueError(f"order {order} appears twice")
        revisions[order] = order_revision(task)
    if not revisions:
        # A taskless or legacy plan has no order identity: nothing is
        # invented for it (Dot, #773 round 2 item 2).
        raise ValueError("a plan with no orders has no order identity")
    plan = approved_revision(decision, revisions)
    orders = tuple(
        OrderIdentity(
            tenant_id=tenant_id,
            project_id=project_id,
            generation=generation,
            repo=repo,
            decision_id=decision,
            approved_revision=plan,
            order_id=order,
            order_revision=rev,
        )
        for order, rev in sorted(revisions.items())
    )
    return FrozenPlan(approved_revision=plan, orders=orders)


Drift = Literal["same", "revised", "added", "removed"]


def drift(frozen: FrozenPlan, current: Iterable[Task]) -> dict[str, Drift]:
    """How each order reads now against what was approved.

    ``same``: unchanged since approval. ``revised``: its content changed, so
    it is not the approved order. ``added``: not in the approved plan.
    ``removed``: approved but no longer present.

    The current orders must be this plan's own: a task of another decision,
    or an order that appears twice, is refused rather than compared (Dot,
    #773 item 1). The caller binds tenant, project, repo and generation; the
    frozen plan already carries them."""
    approved = frozen.by_order()
    decisions = {o.decision_id for o in frozen.orders}
    if not decisions:
        raise ValueError("a frozen plan with no orders cannot be compared")
    out: dict[str, Drift] = {}
    for task in current:
        if canonical_id(str(task.decision_id)) not in decisions:
            raise ValueError(f"task {task.id} belongs to another decision")
        order = canonical_id(str(task.id))
        if order in out:
            raise ValueError(f"order {order} appears twice")
        if order not in approved:
            out[order] = "added"
        elif approved[order].order_revision == order_revision(task):
            out[order] = "same"
        else:
            out[order] = "revised"
    for order in approved:
        out.setdefault(order, "removed")
    return out
