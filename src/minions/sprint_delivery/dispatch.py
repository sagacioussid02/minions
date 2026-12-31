"""Atomically reserve and enqueue approved cross-sprint work.

Stage entry point only: a production adapter must supply the canonical
lifecycle transaction and queue writes on the same database connection.
This module never calls a platform or bypasses an existing worker guard.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol
from uuid import UUID, uuid4

from minions.sprint_delivery.continuity import (
    ContinuitySnapshot,
    WorkScope,
    continuity_blocker,
)
from minions.sprint_delivery.policy import reliable_sprint_delivery_enabled


@dataclass(frozen=True)
class DispatchKey:
    tenant_id: UUID
    project_id: str
    sprint_id: UUID
    revision_id: UUID
    decision_id: UUID
    task_id: UUID


@dataclass(frozen=True)
class Lease:
    job_id: UUID
    worker_id: str
    attempt: int
    claimed_at: datetime


@dataclass(frozen=True)
class CurrentDispatch:
    key: DispatchKey
    approved_revision_id: UUID | None
    lease: Lease
    budget_allowed: bool
    scope: WorkScope
    occupancy: ContinuitySnapshot


@dataclass(frozen=True)
class DispatchClaim:
    claim_id: UUID
    key: DispatchKey
    lease: Lease
    scope: WorkScope


@dataclass(frozen=True)
class DispatchResult:
    claim: DispatchClaim | None
    queued: bool = False
    blocker: str | None = None


class DispatchTransaction(Protocol):
    """Same connection for live evidence, durable occupancy, and enqueue.

    Lock the tenant/project occupancy domain, and prevent concurrent lease,
    revision and budget updates until commit. Keep claim occupancy while an
    external effect is uncertain. Caller must not infer a terminal result
    from an expired job lease. Returning None from read_current fails closed.
    """

    def read_current(self, key: DispatchKey) -> CurrentDispatch | None: ...
    def find_claim(self, key: DispatchKey) -> DispatchClaim | None: ...
    def reserve(self, claim: DispatchClaim) -> None: ...
    def enqueue_reserved(self, claim: DispatchClaim) -> None: ...


class DispatchAuthority(Protocol):
    def locked_dispatch(
        self, tenant_id: UUID, project_id: str
    ) -> AbstractContextManager[DispatchTransaction]: ...


def claim_approved_dispatch(
    authority: DispatchAuthority, *, key: DispatchKey, lease: Lease
) -> DispatchResult:
    """One outcome under one transaction, with no remote side effects."""
    if not reliable_sprint_delivery_enabled(key.tenant_id):
        return DispatchResult(None, blocker="sprint overlap is disabled")
    if (
        not key.project_id.strip()
        or not lease.worker_id.strip()
        or lease.attempt < 1
        or lease.claimed_at.utcoffset() is None
    ):
        return DispatchResult(None, blocker="dispatch identity is incomplete")
    with authority.locked_dispatch(key.tenant_id, key.project_id) as tx:
        current = tx.read_current(key)
        if current is None or current.key != key:
            return DispatchResult(None, blocker="current task identity is not verified")
        if current.approved_revision_id != key.revision_id:
            return DispatchResult(None, blocker="current revision is not separately approved")
        if current.lease != lease:
            return DispatchResult(None, blocker="current job lease does not match")
        existing = tx.find_claim(key)
        if existing is not None:
            if existing.key != key or existing.scope != current.scope:
                return DispatchResult(None, blocker="prior claim needs reconciliation")
            if existing.lease != lease:
                return DispatchResult(None, blocker="prior claim belongs to another lease")
            return DispatchResult(existing)
        if not current.budget_allowed:
            return DispatchResult(None, blocker="current budget permission is not verified")
        snapshot = replace(current.occupancy, phase="dispatch", separately_approved=True)
        blocker = continuity_blocker(current.scope, snapshot)
        if blocker is not None:
            return DispatchResult(None, blocker=blocker)
        claim = DispatchClaim(uuid4(), key, lease, current.scope)
        tx.reserve(claim)
        tx.enqueue_reserved(claim)
        return DispatchResult(claim, queued=True)
