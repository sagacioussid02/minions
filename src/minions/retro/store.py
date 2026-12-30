"""Retro store: the shared interface and the JSON backend (company-knowledge K-4).

Always go through ``store_factory.make_retro_store``. Rules every backend
keeps:

- one retro per (tenant, project, generation, decision, window), by its id;
- a ``written`` or ``unverified`` retro is never changed again;
- a failure moves an absent or ``pending`` retro to ``pending`` with one more
  attempt, and to ``unverified`` once more than ``MAX_RETRIES`` retries failed;
- one addendum per (retro, source kind, source ref, source revision).
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from minions.retro.model import MAX_RETRIES, Addendum, Retro, RetroScope, RetroStatus

FINAL = ("written", "unverified")


class RetroStoreLike(Protocol):
    def get(self, retro_id: str) -> Retro | None: ...

    def write(self, retro: Retro) -> Retro: ...

    def fail(
        self, scope: RetroScope, terminal_receipt_id: str, error: str, now: datetime
    ) -> Retro: ...

    def put_addendum(self, addendum: Addendum) -> Addendum | None: ...

    def addenda_for(self, retro_id: str) -> list[Addendum]: ...

    def for_scope(self, tenant_id: str, project_id: str, generation: int) -> list[Retro]: ...


class RetroScopeError(PermissionError):
    """A scoped read without the tenant scope of the tenant it reads."""


def require_scope(tenant_id: str) -> str:
    """The active tenant scope, which must be exactly ``tenant_id``: a tenant
    id the caller passes is never authorization by itself (Dot, #788)."""
    from uuid import UUID

    from minions.db.connection import active_tenant

    active = active_tenant()
    try:
        wanted = str(UUID(str(tenant_id)))
        if active is None or str(UUID(str(active))) != wanted:
            raise RetroScopeError("a scoped retro read needs that tenant's own scope")
    except ValueError as exc:
        raise RetroScopeError("a scoped retro read needs a tenant id") from exc
    return wanted


def pending_after_failure(
    existing: Retro | None,
    scope: RetroScope,
    terminal_receipt_id: str,
    error: str,
    now: datetime,
) -> Retro:
    """The record after one more failed attempt. A final record is returned
    unchanged."""
    if existing is not None and existing.status in FINAL:
        return existing
    attempts = (existing.attempts if existing is not None else 0) + 1
    status: RetroStatus = "unverified" if attempts > MAX_RETRIES else "pending"
    return Retro(
        id=scope.retro_id,
        tenant_id=scope.tenant_id,
        project_id=scope.project_id,
        project=scope.project,
        generation=scope.generation,
        decision_id=scope.decision_id,
        window_start=scope.window_start,
        terminal_receipt_id=terminal_receipt_id,
        status=status,
        attempts=attempts,
        last_error=error[:200],
        created_at=existing.created_at if existing is not None else now,
    )


def check_scope(retro: Retro) -> None:
    if retro.id != retro.scope.retro_id:
        raise ValueError("retro id does not match its scope")


class RetroStore:
    """JSON backend, for local runs without a database."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"retros": {}, "addenda": {}}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        data.setdefault("retros", {})
        data.setdefault("addenda", {})
        return data

    @contextlib.contextmanager
    def _locked(self) -> Iterator[dict[str, Any]]:
        with self._lock:
            data = self._load()
            yield data
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, indent=2, default=str))
            tmp.replace(self.path)

    def get(self, retro_id: str) -> Retro | None:
        with self._lock:
            raw = self._load()["retros"].get(retro_id)
        return Retro.model_validate(raw) if raw else None

    def write(self, retro: Retro) -> Retro:
        check_scope(retro)
        if retro.status != "written":
            raise ValueError("write() stores written retros only")
        with self._locked() as data:
            raw = data["retros"].get(retro.id)
            if raw is not None:
                existing = Retro.model_validate(raw)
                if existing.status in FINAL:
                    return existing
                retro = retro.model_copy(
                    update={"attempts": existing.attempts, "created_at": existing.created_at}
                )
            data["retros"][retro.id] = retro.model_dump(mode="json")
            return retro

    def fail(self, scope: RetroScope, terminal_receipt_id: str, error: str, now: datetime) -> Retro:
        with self._locked() as data:
            raw = data["retros"].get(scope.retro_id)
            existing = Retro.model_validate(raw) if raw else None
            after = pending_after_failure(existing, scope, terminal_receipt_id, error, now)
            if after is not existing:
                data["retros"][after.id] = after.model_dump(mode="json")
            return after

    def put_addendum(self, addendum: Addendum) -> Addendum | None:
        with self._locked() as data:
            if addendum.retro_id not in data["retros"]:
                raise ValueError("an addendum needs its retro")
            if addendum.id in data["addenda"]:
                return None
            data["addenda"][addendum.id] = addendum.model_dump(mode="json")
            return addendum

    def for_scope(self, tenant_id: str, project_id: str, generation: int) -> list[Retro]:
        """Every retro of one tenant, canonical project and generation, any
        status, oldest window first (company-knowledge K-5 closes). Only
        inside that tenant's own scope."""
        tenant_id = require_scope(tenant_id)
        with self._lock:
            rows = list(self._load()["retros"].values())
        out = [Retro.model_validate(r) for r in rows]
        from uuid import UUID

        def same(a: object, b: object) -> bool:
            try:
                return UUID(str(a)) == UUID(str(b))
            except ValueError:
                return False

        mine = [
            r
            for r in out
            if same(r.tenant_id, tenant_id)
            and same(r.project_id, project_id)
            and r.generation == generation
        ]
        return sorted(mine, key=lambda r: (r.window_start, r.id))

    def addenda_for(self, retro_id: str) -> list[Addendum]:
        with self._lock:
            rows = self._load()["addenda"].values()
        out = [Addendum.model_validate(r) for r in rows if r.get("retro_id") == retro_id]
        return sorted(out, key=lambda a: (a.created_at, a.id))
