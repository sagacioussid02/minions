"""Stage receipt store: the shared interface and the JSON backend (T-1b, #751).

Always go through ``store_factory.make_stage_receipt_store``. Rules every
backend keeps:

- receipts are append-only: nothing is updated or deleted;
- one receipt per (tenant, idempotency key); writing the same event again is
  ``duplicate``, and a different receipt under the same key is ``conflict``
  (the first one stands);
- reads are scoped to one tenant and project.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Literal, Protocol

from minions.stage_receipts.model import StageReceipt

PutResult = Literal["written", "duplicate", "conflict"]


class StageReceiptStoreLike(Protocol):
    def put(self, receipt: StageReceipt) -> PutResult: ...

    def for_decisions(
        self, tenant_id: str, project: str, decision_ids: Iterable[str]
    ) -> list[StageReceipt]: ...


def compare(existing: StageReceipt, new: StageReceipt) -> PutResult:
    """A later observation of the same event is a duplicate: only the time it
    was seen differs. Any other difference under the same key is a conflict."""
    seen = {"observed_at"}
    same = existing.model_dump(exclude=seen) == new.model_dump(exclude=seen)
    return "duplicate" if same else "conflict"


def ordered(receipts: Iterable[StageReceipt]) -> list[StageReceipt]:
    return sorted(receipts, key=lambda r: (r.source_time, r.kind, r.id))


class StageReceiptStore:
    """JSON backend, for local runs without a database."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"receipts": {}}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        data.setdefault("receipts", {})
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

    def put(self, receipt: StageReceipt) -> PutResult:
        key = f"{receipt.tenant_id}:{receipt.idempotency_key}"
        with self._locked() as data:
            raw = data["receipts"].get(key)
            if raw is not None:
                return compare(StageReceipt.model_validate(raw), receipt)
            data["receipts"][key] = receipt.model_dump(mode="json")
            return "written"

    def for_decisions(
        self, tenant_id: str, project: str, decision_ids: Iterable[str]
    ) -> list[StageReceipt]:
        want = {str(d) for d in decision_ids}
        with self._lock:
            rows = list(self._load()["receipts"].values())
        return ordered(
            r
            for r in (StageReceipt.model_validate(x) for x in rows)
            if r.tenant_id == tenant_id and r.project == project and r.decision_id in want
        )
