"""Approved plan store: immutable approvals and their epochs (T-2, #751).

Always go through ``approval_store_factory.make_approval_store``. One
**approval record** is written per approval event of a decision's plan: the
recorded source envelope (the approved structured plan exactly as approved
and every input materialization reads), the orders frozen from it, and a
fresh **authorization epoch**. The epoch is the consent: a UUID minted for
that approval event, never derived from content, so revoking a plan and
approving the same content again is a new epoch and nothing revives by
matching a hash (Dot, #773 item 4).

Rules every backend keeps (Dot, #786 round 1):

- **The store derives the orders.** A caller passes the approved plan, never
  frozen orders: the store materializes them itself, and every read
  re-materializes from the recorded source and compares the orders, plan
  positions and revisions exactly.
- **An approval event has a durable id.** The caller passes the id of the
  approval event (the decision's approval record); the idempotency key is
  (tenant, decision, event id). Writing the same event again is
  ``duplicate`` only when the whole record matches; anything else under that
  event is a conflict and is refused. Times are compared in UTC.
- **One decision, one scope.** Every approval of a decision has the same
  tenant, project, generation and repo; another scope is refused.
- **Order is authoritative and monotonic.** Approvals of one decision are
  numbered 1, 2, ... each naming the one before. A new approval must be later
  than the latest approval and every revocation of that decision: a delayed,
  older event is refused and can never become current.
- **Current** is the latest approval while it is not revoked; a revoked
  latest leaves none (an older approval is never resurrected).
- Every read verifies the whole chain (contiguous numbers, links, scope,
  strictly increasing times, keys, revocations) in one snapshot, and refuses
  a chain that does not verify.
- Append-only; a record is written whole or not at all; inside
  ``tenant_scope`` only that tenant is reachable.

Dark: nothing records or reads approvals yet. The claim step will.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from minions.db.connection import active_tenant
from minions.models.sprint_plan import StructuredSprintPlan
from minions.orders.identity import OrderIdentity
from minions.orders.materialize import (
    ApprovalScope,
    approved_source,
    materialize,
    rematerialize,
    sha256_of,
    source_revision_of,
)

RecordResult = Literal["written", "duplicate"]


class TenantScopeError(PermissionError):
    """A read or write for another tenant than the active ``tenant_scope``."""


class ApprovalConflictError(ValueError):
    """The same approval event or revocation, recorded with other content."""


class StaleApprovalError(ValueError):
    """An approval older than the decision's latest approval or revocation."""


class ChainError(ValueError):
    """A stored approval chain that does not verify."""


def _utc(v: datetime) -> datetime:
    if v.tzinfo is None or v.utcoffset() is None:
        raise ValueError("times must be timezone-aware")
    return v.astimezone(UTC)


def _uuid(v: object) -> str:
    if not isinstance(v, (str, UUID)):
        raise ValueError("expected a UUID")
    return str(UUID(str(v).strip()))


def idempotency_key(scope: ApprovalScope, approval_event_id: str) -> str:
    """One approval event of one decision: its durable id, not its time."""
    return sha256_of(
        {
            "v": 2,
            "tenant": scope.tenant_id,
            "decision": scope.decision_id,
            "event": _uuid(approval_event_id),
        }
    )


class ApprovalRecord(BaseModel):
    """One approval event of one decision's plan. Immutable once written."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    epoch: str
    approval_event_id: str
    scope: ApprovalScope
    sequence: int
    supersedes: str | None
    source: dict[str, Any]
    source_revision: str
    approved_revision: str
    orders: tuple[OrderIdentity, ...]
    #: order id -> plan position
    paths: dict[str, str]
    approved_at: datetime
    approved_by: str
    idempotency_key: str

    @field_validator("epoch", "approval_event_id", mode="before")
    @classmethod
    def _ids(cls, v: object) -> str:
        return _uuid(v)

    @field_validator("supersedes", mode="before")
    @classmethod
    def _supersedes(cls, v: object) -> str | None:
        return None if v is None else _uuid(v)

    @field_validator("sequence", mode="before")
    @classmethod
    def _sequence(cls, v: object) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise ValueError("sequence is a positive integer")
        return v

    @field_validator("approved_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        return _utc(v)

    @field_validator("approved_by")
    @classmethod
    def _actor(cls, v: str) -> str:
        if not v or v != v.strip() or len(v) > 256:
            raise ValueError("approved_by must name who approved")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> ApprovalRecord:
        """The record is exactly what its recorded source materializes to."""
        if (self.sequence == 1) != (self.supersedes is None):
            raise ValueError("only the first approval supersedes nothing")
        if self.supersedes == self.epoch:
            raise ValueError("an approval cannot supersede itself")
        if source_revision_of(self.source) != self.source_revision:
            raise ValueError("the stored source does not match its revision")
        m = rematerialize(self.source, self.scope)
        if m.source_revision != self.source_revision:
            raise ValueError("the stored source does not materialize to its revision")
        if (
            m.frozen.approved_revision != self.approved_revision
            or m.frozen.orders != self.orders
            or m.paths != self.paths
        ):
            raise ValueError("the stored orders are not the ones the approved source gives")
        if idempotency_key(self.scope, self.approval_event_id) != self.idempotency_key:
            raise ValueError("the idempotency key is not this approval event's")
        return self

    def content(self) -> dict[str, Any]:
        """What a repeated write of the same event must match exactly."""
        return self.model_dump(mode="json", exclude={"epoch", "sequence", "supersedes"})


class Revocation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    epoch: str
    revoked_at: datetime
    revoked_by: str
    reason: str

    @field_validator("tenant_id", "epoch", mode="before")
    @classmethod
    def _uuid(cls, v: object) -> str:
        return _uuid(v)

    @field_validator("revoked_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        return _utc(v)

    @field_validator("revoked_by", "reason")
    @classmethod
    def _text(cls, v: str) -> str:
        if not v or v != v.strip() or len(v) > 2000:
            raise ValueError("required")
        return v


def verify_chain(
    records: Iterable[ApprovalRecord], revocations: Iterable[Revocation]
) -> list[ApprovalRecord]:
    """One decision's approvals, verified whole, in order."""
    chain = sorted(records, key=lambda r: r.sequence)
    by_epoch: dict[str, ApprovalRecord] = {}
    for i, r in enumerate(chain):
        if r.sequence != i + 1:
            raise ChainError("approval numbers are not contiguous from 1")
        if r.epoch in by_epoch:
            raise ChainError("an epoch appears twice")
        if i:
            prev = chain[i - 1]
            if r.supersedes != prev.epoch:
                raise ChainError("an approval does not supersede the one before it")
            if r.scope != prev.scope:
                raise ChainError("approvals of one decision with different scopes")
            if r.approved_at <= prev.approved_at:
                raise ChainError("approval times do not increase")
        by_epoch[r.epoch] = r
    keys = [r.idempotency_key for r in chain]
    if len(set(keys)) != len(keys):
        raise ChainError("one approval event recorded twice")
    seen: set[str] = set()
    for rev in revocations:
        rec = by_epoch.get(rev.epoch)
        if rec is None:
            raise ChainError("a revocation of an approval outside this chain")
        if rev.epoch in seen:
            raise ChainError("an approval revoked twice")
        seen.add(rev.epoch)
        if rev.tenant_id != rec.scope.tenant_id or rev.revoked_at < rec.approved_at:
            raise ChainError("a revocation that does not fit its approval")
    return chain


def current_of(chain: list[ApprovalRecord], revoked: set[str]) -> ApprovalRecord | None:
    """The latest approval while it is not revoked; never an older one."""
    if not chain:
        return None
    latest = chain[-1]
    return None if latest.epoch in revoked else latest


def next_record(
    chain: list[ApprovalRecord],
    revocations: list[Revocation],
    scope: ApprovalScope,
    plan: StructuredSprintPlan,
    *,
    war_room_id: str | None,
    approval_event_id: str,
    approved_at: datetime,
    approved_by: str,
) -> tuple[ApprovalRecord, RecordResult]:
    """The record to append after a verified chain, or the duplicate."""
    at = _utc(approved_at)
    envelope, _revision = approved_source(plan, war_room_id)
    m = materialize(plan, scope=scope, project="-", war_room_id=war_room_id)
    key = idempotency_key(scope, approval_event_id)
    candidate = ApprovalRecord(
        epoch=str(uuid4()),
        approval_event_id=approval_event_id,
        scope=scope,
        sequence=len(chain) + 1,
        supersedes=chain[-1].epoch if chain else None,
        source=envelope,
        source_revision=m.source_revision,
        approved_revision=m.frozen.approved_revision,
        orders=m.frozen.orders,
        paths=dict(m.paths),
        approved_at=at,
        approved_by=approved_by,
        idempotency_key=key,
    )
    for r in chain:
        if r.idempotency_key == key:
            if r.content() != candidate.content():
                raise ApprovalConflictError("this approval event was recorded with other content")
            return r, "duplicate"
    if chain and chain[0].scope != scope:
        raise ApprovalConflictError("this decision's approvals have another scope")
    newest = max(
        [r.approved_at for r in chain] + [v.revoked_at for v in revocations],
        default=None,
    )
    if newest is not None and at <= newest:
        raise StaleApprovalError(
            "an approval no later than this decision's latest approval or revocation"
        )
    return candidate, "written"


def check_revocation(
    chain: list[ApprovalRecord], revocations: list[Revocation], r: Revocation
) -> RecordResult | None:
    """``duplicate`` for the same revocation, None to write it; refuses others."""
    rec = next((c for c in chain if c.epoch == r.epoch), None)
    if rec is None:
        raise ValueError("no such approval epoch for this decision")
    if r.revoked_at < rec.approved_at:
        raise ValueError("a revocation before its approval")
    for v in revocations:
        if v.epoch == r.epoch:
            if v != r:
                raise ApprovalConflictError("this approval was revoked with other details")
            return "duplicate"
    return None


class ApprovalStoreLike(Protocol):
    def record(
        self,
        scope: ApprovalScope,
        plan: StructuredSprintPlan,
        *,
        war_room_id: str | None,
        approval_event_id: str,
        approved_at: datetime,
        approved_by: str,
    ) -> tuple[ApprovalRecord, RecordResult]: ...

    def revoke(self, decision_id: str, revocation: Revocation) -> RecordResult: ...

    def history(self, tenant_id: str, decision_id: str) -> list[ApprovalRecord]: ...

    def current(self, tenant_id: str, decision_id: str) -> ApprovalRecord | None: ...


def scoped_tenant() -> str | None:
    t = active_tenant()
    return None if t is None else str(UUID(str(t)))


def check_scope(tenant_id: str) -> None:
    t = scoped_tenant()
    if t is not None and t != _uuid(tenant_id):
        raise TenantScopeError("a tenant scope cannot reach another tenant's approvals")


class ApprovalStore:
    """JSON backend, for local runs without a database. Every operation,
    reads included, holds one exclusive lock for its whole read."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock_path = path.with_name(path.name + ".lock")

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"approvals": [], "revocations": []}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        data.setdefault("approvals", [])
        data.setdefault("revocations", [])
        return data

    def _replace(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid4().hex}.tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str))
        tmp.replace(self.path)

    @staticmethod
    def _decision(
        data: dict[str, Any], tenant: str, decision: str
    ) -> tuple[list[ApprovalRecord], list[Revocation]]:
        records = [
            ApprovalRecord.model_validate(r)
            for r in data["approvals"]
            if r["scope"]["tenant_id"] == tenant and r["scope"]["decision_id"] == decision
        ]
        epochs = {r.epoch for r in records}
        revs = [
            Revocation.model_validate(v)
            for v in data["revocations"]
            if v["tenant_id"] == tenant and v["epoch"] in epochs
        ]
        return verify_chain(records, revs), revs

    def record(
        self,
        scope: ApprovalScope,
        plan: StructuredSprintPlan,
        *,
        war_room_id: str | None,
        approval_event_id: str,
        approved_at: datetime,
        approved_by: str,
    ) -> tuple[ApprovalRecord, RecordResult]:
        check_scope(scope.tenant_id)
        with self._exclusive():
            data = self._load()
            chain, revs = self._decision(data, scope.tenant_id, scope.decision_id)
            rec, result = next_record(
                chain,
                revs,
                scope,
                plan,
                war_room_id=war_room_id,
                approval_event_id=approval_event_id,
                approved_at=approved_at,
                approved_by=approved_by,
            )
            if result == "written":
                data["approvals"].append(rec.model_dump(mode="json"))
                self._replace(data)
            return rec, result

    def revoke(self, decision_id: str, revocation: Revocation) -> RecordResult:
        check_scope(revocation.tenant_id)
        with self._exclusive():
            data = self._load()
            chain, revs = self._decision(data, revocation.tenant_id, _uuid(decision_id))
            dup = check_revocation(chain, revs, revocation)
            if dup is not None:
                return dup
            data["revocations"].append(revocation.model_dump(mode="json"))
            self._replace(data)
            return "written"

    def history(self, tenant_id: str, decision_id: str) -> list[ApprovalRecord]:
        check_scope(tenant_id)
        with self._exclusive():
            return self._decision(self._load(), _uuid(tenant_id), _uuid(decision_id))[0]

    def current(self, tenant_id: str, decision_id: str) -> ApprovalRecord | None:
        check_scope(tenant_id)
        with self._exclusive():
            chain, revs = self._decision(self._load(), _uuid(tenant_id), _uuid(decision_id))
            return current_of(chain, {v.epoch for v in revs})

    @contextlib.contextmanager
    def holding(self, tenant_id: str, decision_id: str) -> Iterator[ApprovalRecord | None]:
        """The current approval, with the store's lock held until the block
        ends, so no record or revocation lands meanwhile (the order claim
        store reads authority this way, #809 r2)."""
        check_scope(tenant_id)
        with self._exclusive():
            chain, revs = self._decision(self._load(), _uuid(tenant_id), _uuid(decision_id))
            yield current_of(chain, {v.epoch for v in revs})
