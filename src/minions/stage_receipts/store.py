"""Stage receipt store: the shared interface and the JSON backend (T-1b, #751).

Always go through ``store_factory.make_stage_receipt_store``. Rules every
backend keeps:

- receipts are append-only: nothing is updated or deleted;
- one receipt per (tenant, idempotency key); writing the same scoped event
  again is ``duplicate``, and a different receipt under the same key is
  ``conflict`` (the first one stands);
- reads are scoped to one tenant, the project's canonical id and a set of
  decisions;
- inside ``tenant_scope`` a store reads and writes only that tenant, as RLS
  does for Postgres: another tenant's write is refused and its read is empty.
  Tenant ids are compared in one spelling, so the same tenant written in
  another case is never refused.

The JSON backend holds an exclusive lock on a lock file beside the store for
every read-modify-replace, so two store instances, or two processes, never
lose each other's appends.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from minions.db.connection import active_tenant
from minions.stage_receipts.model import StageReceipt, canonical_id

PutResult = Literal["written", "duplicate", "conflict"]


class StageReceiptStoreLike(Protocol):
    def put(self, receipt: StageReceipt) -> PutResult: ...

    def for_decisions(
        self, tenant_id: str, project_id: str, decision_ids: Iterable[str]
    ) -> list[StageReceipt]: ...


class TenantScopeError(PermissionError):
    """A write for another tenant than the active ``tenant_scope``."""


def compare(existing: StageReceipt, new: StageReceipt) -> PutResult:
    """A later observation of the same event is a duplicate: only the time it
    was seen differs. Any other difference under the same key is a conflict."""
    seen = {"observed_at"}
    same = existing.model_dump(exclude=seen) == new.model_dump(exclude=seen)
    return "duplicate" if same else "conflict"


def ordered(receipts: Iterable[StageReceipt]) -> list[StageReceipt]:
    return sorted(receipts, key=lambda r: (r.source_time, r.kind, r.id))


def scoped_tenant() -> str | None:
    """The active ``tenant_scope`` in the receipts' spelling, or None."""
    scoped = active_tenant()
    return None if scoped is None else str(UUID(str(scoped)))


def check_write_scope(receipt: StageReceipt) -> None:
    scoped = scoped_tenant()
    if scoped is not None and scoped != receipt.tenant_id:
        raise TenantScopeError("a tenant scope cannot write another tenant's receipt")


def scope_args(
    tenant_id: str, project_id: str, decision_ids: Iterable[str]
) -> tuple[str, str, set[str]]:
    """The read's tenant, project and decisions in the receipts' own spelling."""
    return (
        str(UUID(str(tenant_id))),
        str(UUID(str(project_id))),
        {canonical_id(str(d)) for d in decision_ids},
    )


def read_allowed(tenant_id: str) -> bool:
    scoped = scoped_tenant()
    return scoped is None or scoped == tenant_id


class StageReceiptStore:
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
            return {"receipts": {}}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        data.setdefault("receipts", {})
        return data

    def _replace(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid4().hex}.tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str))
        tmp.replace(self.path)

    def put(self, receipt: StageReceipt) -> PutResult:
        check_write_scope(receipt)
        key = f"{receipt.tenant_id}:{receipt.idempotency_key}"
        with self._exclusive():
            data = self._load()
            raw = data["receipts"].get(key)
            if raw is not None:
                return compare(StageReceipt.model_validate(raw), receipt)
            data["receipts"][key] = receipt.model_dump(mode="json")
            self._replace(data)
            return "written"

    def for_decisions(
        self, tenant_id: str, project_id: str, decision_ids: Iterable[str]
    ) -> list[StageReceipt]:
        tenant, project, want = scope_args(tenant_id, project_id, decision_ids)
        if not read_allowed(tenant):
            return []
        with self._exclusive():
            rows = list(self._load()["receipts"].values())
        out = []
        for raw in rows:
            r = StageReceipt.model_validate(raw)
            if r.tenant_id == tenant and r.project_id == project and r.decision_id in want:
                out.append(r)
        return ordered(out)
