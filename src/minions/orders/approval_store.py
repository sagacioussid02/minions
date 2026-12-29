"""Approved plan store: immutable approvals and their epochs (T-2, #751).

Always go through ``approval_store_factory.make_approval_store``. One
**approval record** is written when an approved sprint plan is frozen: the
approved structured plan exactly as approved, its source revision, the
orders frozen from it (``orders.materialize``), and a fresh **authorization
epoch**. The epoch is the consent: a UUID minted for that approval event,
never derived from content, so revoking a plan and approving the same
content again is a new epoch and nothing revives by matching a hash (Dot,
#773 item 4).

Rules every backend keeps:

- records and revocations are append-only: nothing is updated or deleted;
- one record per (tenant, idempotency key): writing the same approval
  event again is ``duplicate`` and returns the stored record, with the
  epoch it already has;
- approvals of one decision are numbered 1, 2, ... in order, each naming
  the one it supersedes; two concurrent writes never share a number;
- the **current** approval of a decision is its latest record, and only
  while that record is not revoked. A revoked latest record leaves no
  current approval: an older one is never resurrected;
- a record is written whole or not at all (no partial freeze on a crash);
- inside ``tenant_scope`` a store reads and writes only that tenant, as RLS
  does for Postgres.

Dark: nothing records or reads approvals yet. The claim step will.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from minions.db.connection import active_tenant
from minions.orders.identity import OrderIdentity, approved_revision
from minions.orders.materialize import (
    ApprovalScope,
    MaterializedPlan,
    order_id_for,
    sha256_of,
    source_revision_of,
)

RecordResult = Literal["written", "duplicate"]


class TenantScopeError(PermissionError):
    """A read or write for another tenant than the active ``tenant_scope``."""


class ApprovalRecord(BaseModel):
    """One approval event of one decision's plan. Immutable once written."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    epoch: str
    scope: ApprovalScope
    sequence: int
    supersedes: str | None
    source_revision: str
    approved_revision: str
    approved_plan: dict[str, Any]
    orders: tuple[OrderIdentity, ...]
    #: order id -> plan position
    paths: dict[str, str]
    approved_at: datetime
    approved_by: str
    idempotency_key: str

    @field_validator("epoch", "supersedes", mode="before")
    @classmethod
    def _epoch(cls, v: object) -> str | None:
        if v is None:
            return None
        return str(UUID(str(v)))

    @field_validator("approved_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None or v.utcoffset() is None:
            raise ValueError("approved_at must be timezone-aware")
        return v

    @field_validator("approved_by")
    @classmethod
    def _actor(cls, v: str) -> str:
        if not v or v != v.strip() or len(v) > 256:
            raise ValueError("approved_by must name who approved")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> ApprovalRecord:
        """The frozen orders are exactly this plan's, in this scope."""
        if self.sequence < 1:
            raise ValueError("sequence starts at 1")
        if (self.sequence == 1) != (self.supersedes is None):
            raise ValueError("only the first approval supersedes nothing")
        if not self.orders:
            raise ValueError("an approval freezes at least one order")
        s = self.scope
        revisions: dict[str, str] = {}
        for o in self.orders:
            if (o.tenant_id, o.project_id, o.generation, o.repo, o.decision_id) != (
                s.tenant_id, s.project_id, s.generation, s.repo, s.decision_id,
            ):  # fmt: skip
                raise ValueError("an order outside the approval's scope")
            if o.approved_revision != self.approved_revision:
                raise ValueError("an order frozen under another plan revision")
            revisions[o.order_id] = o.order_revision
        if len(revisions) != len(self.orders):
            raise ValueError("an order appears twice")
        if approved_revision(s.decision_id, revisions) != self.approved_revision:
            raise ValueError("the plan revision does not match its orders")
        if set(self.paths) != set(revisions):
            raise ValueError("every order needs its plan position, and only those")
        for order_id, path in self.paths.items():
            if order_id_for(s.decision_id, path) != order_id:
                raise ValueError(f"order {order_id} is not the order at {path}")
        if source_revision_of(self.approved_plan) != self.source_revision:
            raise ValueError("the stored plan is not the approved source")
        return self

    def key(self) -> dict[str, Any]:
        """The stored content compared on a repeated write."""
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
        return str(UUID(str(v)))

    @field_validator("revoked_by", "reason")
    @classmethod
    def _text(cls, v: str) -> str:
        if not v or v != v.strip():
            raise ValueError("required")
        return v


def idempotency_key(
    scope: ApprovalScope, revision: str, approved_at: datetime, approved_by: str
) -> str:
    """One approval event: this decision's plan revision, approved by this
    actor at this time. The same event written twice is one record."""
    return sha256_of(
        {
            "v": 1,
            "tenant": scope.tenant_id,
            "decision": scope.decision_id,
            "revision": revision,
            "at": approved_at.isoformat(),
            "by": approved_by,
        }
    )


def new_record(
    scope: ApprovalScope,
    plan: MaterializedPlan,
    approved_plan: dict[str, Any],
    *,
    approved_at: datetime,
    approved_by: str,
    sequence: int,
    supersedes: str | None,
) -> ApprovalRecord:
    if not approved_plan:
        raise ValueError("the approved plan itself is required")
    return ApprovalRecord(
        epoch=str(uuid4()),
        scope=scope,
        sequence=sequence,
        supersedes=supersedes,
        source_revision=plan.source_revision,
        approved_revision=plan.frozen.approved_revision,
        approved_plan=approved_plan,
        orders=plan.frozen.orders,
        paths=dict(plan.paths),
        approved_at=approved_at,
        approved_by=approved_by,
        idempotency_key=idempotency_key(
            scope, plan.frozen.approved_revision, approved_at, approved_by
        ),
    )


class ApprovalStoreLike(Protocol):
    def record(
        self,
        scope: ApprovalScope,
        plan: MaterializedPlan,
        approved_plan: dict[str, Any],
        *,
        approved_at: datetime,
        approved_by: str,
    ) -> tuple[ApprovalRecord, RecordResult]: ...

    def revoke(self, revocation: Revocation) -> RecordResult: ...

    def history(self, tenant_id: str, decision_id: str) -> list[ApprovalRecord]: ...

    def current(self, tenant_id: str, decision_id: str) -> ApprovalRecord | None: ...

    def revoked(self, tenant_id: str, epoch: str) -> bool: ...


def scoped_tenant() -> str | None:
    t = active_tenant()
    return None if t is None else str(UUID(str(t)))


def check_scope(tenant_id: str) -> None:
    t = scoped_tenant()
    if t is not None and t != str(UUID(str(tenant_id))):
        raise TenantScopeError("a tenant scope cannot reach another tenant's approvals")


def check_source(plan: MaterializedPlan, approved_plan: dict[str, Any]) -> None:
    """The stored plan must be the one the orders were frozen from."""
    if source_revision_of(approved_plan) != plan.source_revision:
        raise ValueError("the approved plan does not match the frozen orders' source")


class ApprovalStore:
    """JSON backend, for local runs without a database."""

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
    def _of(data: dict[str, Any], tenant: str, decision: str) -> list[ApprovalRecord]:
        rows = [ApprovalRecord.model_validate(r) for r in data["approvals"]]
        return sorted(
            (r for r in rows if r.scope.tenant_id == tenant and r.scope.decision_id == decision),
            key=lambda r: r.sequence,
        )

    def record(
        self,
        scope: ApprovalScope,
        plan: MaterializedPlan,
        approved_plan: dict[str, Any],
        *,
        approved_at: datetime,
        approved_by: str,
    ) -> tuple[ApprovalRecord, RecordResult]:
        check_scope(scope.tenant_id)
        check_source(plan, approved_plan)
        key = idempotency_key(scope, plan.frozen.approved_revision, approved_at, approved_by)
        with self._exclusive():
            data = self._load()
            prior = self._of(data, scope.tenant_id, scope.decision_id)
            for r in prior:
                if r.idempotency_key == key:
                    return r, "duplicate"
            rec = new_record(
                scope,
                plan,
                approved_plan,
                approved_at=approved_at,
                approved_by=approved_by,
                sequence=len(prior) + 1,
                supersedes=prior[-1].epoch if prior else None,
            )
            data["approvals"].append(rec.model_dump(mode="json"))
            self._replace(data)
            return rec, "written"

    def revoke(self, revocation: Revocation) -> RecordResult:
        check_scope(revocation.tenant_id)
        with self._exclusive():
            data = self._load()
            known = {(r["scope"]["tenant_id"], r["epoch"]) for r in data["approvals"]}
            if (revocation.tenant_id, revocation.epoch) not in known:
                raise ValueError("no such approval epoch for this tenant")
            for r in data["revocations"]:
                if (r["tenant_id"], r["epoch"]) == (revocation.tenant_id, revocation.epoch):
                    return "duplicate"
            data["revocations"].append(revocation.model_dump(mode="json"))
            self._replace(data)
            return "written"

    def history(self, tenant_id: str, decision_id: str) -> list[ApprovalRecord]:
        check_scope(tenant_id)
        with self._exclusive():
            return self._of(self._load(), str(UUID(str(tenant_id))), str(UUID(str(decision_id))))

    def revoked(self, tenant_id: str, epoch: str) -> bool:
        check_scope(tenant_id)
        t, e = str(UUID(str(tenant_id))), str(UUID(str(epoch)))
        with self._exclusive():
            return any((r["tenant_id"], r["epoch"]) == (t, e) for r in self._load()["revocations"])

    def current(self, tenant_id: str, decision_id: str) -> ApprovalRecord | None:
        records = self.history(tenant_id, decision_id)
        if not records:
            return None
        latest = records[-1]
        return None if self.revoked(tenant_id, latest.epoch) else latest
