"""Startup record store: the shared interface and the JSON backend.

Always go through ``store_factory.make_startup_store``. The rules every
backend keeps (beta-startup-lifecycle S-1, S-3):

- One record per (tenant, project_id, generation); one operation per
  (tenant, project_id, generation, phase), for the project's lifetime.
- Opening an operation twice returns the same operation.
- A claim hands out a new attempt token only while the operation has no
  final outcome and no live lease; a result is accepted only with the live
  token and an unexpired lease, so a stale worker's result is rejected.
- ``verified`` and ``partial`` are final: committed once, never re-run.
  ``blocked`` and ``failed`` are stops: recorded on the record with their
  reason, the lease released, and the same operation can be reopened.
- A superseded generation's tokens stop validating.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from minions.startup.model import OperationPhase, Outcome, StartupOperation, StartupRecord

FINAL_OUTCOMES = frozenset({"verified", "partial"})
STOP_OUTCOMES = frozenset({"blocked", "failed"})
CLAIMABLE = frozenset({"queued", "running"})


def operation_id(tenant_id: object, project_id: object, generation: int, phase: str) -> str:
    """Deterministic: every trigger computes the same id for the same phase."""
    key = (
        f"minions:startup-operation:{uuid.UUID(str(tenant_id))}:"
        f"{uuid.UUID(str(project_id))}:g{generation}:{phase}"
    )
    return str(uuid.uuid5(uuid.NAMESPACE_URL, key))


class StartupStoreLike(Protocol):
    def ensure_record(
        self, tenant_id: str, project_id: str, generation: int, *, conn: Any | None = None
    ) -> StartupRecord: ...

    def get_record(
        self, tenant_id: str, project_id: str, generation: int
    ) -> StartupRecord | None: ...

    def get_operation(self, op_id: str) -> StartupOperation | None: ...

    def open_operation(
        self,
        tenant_id: str,
        project_id: str,
        generation: int,
        phase: OperationPhase,
        *,
        conn: Any | None = None,
    ) -> tuple[StartupOperation, bool]: ...

    def claim(self, op_id: str, *, now: datetime, lease: timedelta) -> StartupOperation | None: ...

    def finish(
        self, op_id: str, attempt_token: str, outcome: Outcome, *, now: datetime
    ) -> bool: ...

    def reopen(self, op_id: str, *, now: datetime) -> StartupOperation | None: ...

    def supersede(self, tenant_id: str, project_id: str, generation: int) -> bool: ...


class StartupStore:
    """JSON file backend for dev and tests. One process; a lock serialises it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    # ---- file -------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"records": {}, "operations": {}}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        data.setdefault("records", {})
        data.setdefault("operations", {})
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    @staticmethod
    def _rkey(tenant_id: object, project_id: object, generation: int) -> str:
        return f"{uuid.UUID(str(tenant_id))}:{uuid.UUID(str(project_id))}:{generation}"

    # ---- records ----------------------------------------------------------

    def ensure_record(
        self, tenant_id: str, project_id: str, generation: int, *, conn: Any | None = None
    ) -> StartupRecord:
        _ = conn
        with self._lock:
            data = self._load()
            key = self._rkey(tenant_id, project_id, generation)
            if key not in data["records"]:
                now = datetime.now(tz=UTC)
                rec = StartupRecord(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    generation=generation,
                    created_at=now,
                    updated_at=now,
                )
                data["records"][key] = rec.model_dump(mode="json")
                self._save(data)
            return StartupRecord.model_validate(data["records"][key])

    def get_record(self, tenant_id: str, project_id: str, generation: int) -> StartupRecord | None:
        raw = self._load()["records"].get(self._rkey(tenant_id, project_id, generation))
        return StartupRecord.model_validate(raw) if raw else None

    # ---- operations -------------------------------------------------------

    def get_operation(self, op_id: str) -> StartupOperation | None:
        raw = self._load()["operations"].get(op_id)
        return StartupOperation.model_validate(raw) if raw else None

    def open_operation(
        self,
        tenant_id: str,
        project_id: str,
        generation: int,
        phase: OperationPhase,
        *,
        conn: Any | None = None,
    ) -> tuple[StartupOperation, bool]:
        _ = conn
        with self._lock:
            data = self._load()
            rkey = self._rkey(tenant_id, project_id, generation)
            if rkey not in data["records"]:
                raise LookupError("no startup record for this generation")
            op_id = operation_id(tenant_id, project_id, generation, phase)
            if op_id in data["operations"]:
                return StartupOperation.model_validate(data["operations"][op_id]), False
            now = datetime.now(tz=UTC)
            op = StartupOperation(
                id=op_id,
                tenant_id=tenant_id,
                project_id=project_id,
                generation=generation,
                phase=phase,
                created_at=now,
                updated_at=now,
            )
            data["operations"][op_id] = op.model_dump(mode="json")
            rec = data["records"][rkey]
            if rec["status"] == "awaiting_completion" and rec["phase"] == phase:
                rec["status"] = "queued"
                rec["updated_at"] = now.isoformat()
            self._save(data)
            return op, True

    def claim(self, op_id: str, *, now: datetime, lease: timedelta) -> StartupOperation | None:
        with self._lock:
            data = self._load()
            raw = data["operations"].get(op_id)
            if raw is None:
                return None
            op = StartupOperation.model_validate(raw)
            rec = data["records"][self._rkey(op.tenant_id, op.project_id, op.generation)]
            if op.committed or op.lease_live(now) or rec["status"] not in CLAIMABLE:
                return None
            op.attempt += 1
            op.attempt_token = str(uuid.uuid4())
            op.lease_until = now + lease
            op.updated_at = now
            data["operations"][op_id] = op.model_dump(mode="json")
            rec["status"] = "running"
            rec["updated_at"] = now.isoformat()
            self._save(data)
            return op

    def finish(self, op_id: str, attempt_token: str, outcome: Outcome, *, now: datetime) -> bool:
        with self._lock:
            data = self._load()
            raw = data["operations"].get(op_id)
            if raw is None:
                return False
            op = StartupOperation.model_validate(raw)
            if op.committed or op.attempt_token != attempt_token or not op.lease_live(now):
                return False  # stale, fenced or already committed
            rkey = self._rkey(op.tenant_id, op.project_id, op.generation)
            rec = data["records"][rkey]
            if rec["status"] == "superseded":
                return False
            if outcome.status in FINAL_OUTCOMES:
                op.committed_at = now
                op.outcome = outcome
            else:
                op.outcome = outcome  # the latest stop, kept for the record
            op.attempt_token = None
            op.lease_until = None
            op.updated_at = now
            data["operations"][op_id] = op.model_dump(mode="json")
            rec.update(
                status=outcome.status,
                reason=outcome.reason,
                block_kind=outcome.block_kind,
                retry_at=outcome.retry_at.isoformat() if outcome.retry_at else None,
                updated_at=now.isoformat(),
            )
            if outcome.baseline_ref is not None:
                rec["baseline_ref"] = outcome.baseline_ref
            if outcome.repo_sha is not None:
                rec["repo_sha"] = outcome.repo_sha
            if outcome.successor_receipt is not None:
                rec["successor_receipt"] = outcome.successor_receipt
            self._save(data)
            return True

    def reopen(self, op_id: str, *, now: datetime) -> StartupOperation | None:
        with self._lock:
            data = self._load()
            raw = data["operations"].get(op_id)
            if raw is None:
                return None
            op = StartupOperation.model_validate(raw)
            rec = data["records"][self._rkey(op.tenant_id, op.project_id, op.generation)]
            if op.committed or rec["status"] not in STOP_OUTCOMES:
                return None
            rec.update(status="queued", retry_at=None, updated_at=now.isoformat())
            op.updated_at = now
            data["operations"][op_id] = op.model_dump(mode="json")
            self._save(data)
            return op

    def supersede(self, tenant_id: str, project_id: str, generation: int) -> bool:
        with self._lock:
            data = self._load()
            rec = data["records"].get(self._rkey(tenant_id, project_id, generation))
            if rec is None or rec["status"] == "superseded":
                return False
            now = datetime.now(tz=UTC).isoformat()
            rec.update(status="superseded", updated_at=now)
            for op_id, raw in data["operations"].items():
                op = StartupOperation.model_validate(raw)
                if (
                    op.generation == generation
                    and op.tenant_id == str(uuid.UUID(str(tenant_id)))
                    and op.project_id == str(uuid.UUID(str(project_id)))
                    and not op.committed
                ):
                    raw.update(attempt_token=None, lease_until=None, updated_at=now)
                    data["operations"][op_id] = raw
            self._save(data)
            return True
