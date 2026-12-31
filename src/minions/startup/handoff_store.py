"""Alpha hand-off store: interface and JSON backend (task 6).

Same 3-file pattern as the startup store: this file, ``handoff_store_postgres``
(migration ``0066_startup_handoff.sql``) and ``handoff_store_factory``.
Every rule lives in :mod:`minions.startup.handoff`; the stores only apply it
atomically.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from minions.startup.authorize import AlphaDisposition
from minions.startup.handoff import (
    Consumer,
    Handoff,
    HandoffRefused,
    check_ack,
    check_block,
    check_close,
    handoff_id,
)
from minions.startup.transitions import ALPHA_INTENT_TYPE


class HandoffStoreLike(Protocol):
    def record(
        self, handoff: Handoff, *, now: datetime, conn: Any | None = None
    ) -> tuple[Handoff, bool]: ...

    def get(self, tenant_id: str, project_id: str, generation: int) -> Handoff | None: ...

    def acknowledge(
        self,
        handoff_id: str,
        consumer: Consumer,
        receipt: dict[str, Any],
        *,
        test_enrollment: bool,
        now: datetime,
    ) -> Handoff: ...

    def close(
        self,
        handoff_id: str,
        consumer: Consumer,
        disposition: AlphaDisposition,
        receipt: dict[str, Any],
        *,
        current_generation: int | None,
        test_enrollment: bool,
        now: datetime,
    ) -> Handoff: ...

    def block(self, handoff_id: str, reason: str, *, now: datetime) -> Handoff: ...


class HandoffStore:
    """JSON file backend for dev and tests. One process; a lock serialises it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    def _get(self, data: dict[str, Any], hid: str) -> Handoff:
        raw = data.get(hid)
        if raw is None:
            raise HandoffRefused("no such hand-off")
        return Handoff.model_validate(raw)

    def _put(self, data: dict[str, Any], h: Handoff) -> Handoff:
        data[h.id] = h.model_dump(mode="json")
        self._save(data)
        return h

    def record(
        self, handoff: Handoff, *, now: datetime, conn: Any | None = None
    ) -> tuple[Handoff, bool]:
        with self._lock:
            data = self._load()
            if handoff.id in data:
                return Handoff.model_validate(data[handoff.id]), False
            h = handoff.model_copy(update={"created_at": now, "updated_at": now})
            return self._put(data, h), True

    def get(self, tenant_id: str, project_id: str, generation: int) -> Handoff | None:
        raw = self._load().get(handoff_id(tenant_id, project_id, generation, ALPHA_INTENT_TYPE))
        return Handoff.model_validate(raw) if raw else None

    def acknowledge(
        self,
        handoff_id: str,
        consumer: Consumer,
        receipt: dict[str, Any],
        *,
        test_enrollment: bool,
        now: datetime,
    ) -> Handoff:
        with self._lock:
            data = self._load()
            h = self._get(data, handoff_id)
            if not check_ack(h, consumer, test_enrollment=test_enrollment):
                return h
            return self._put(
                data,
                h.model_copy(
                    update={
                        "status": "acknowledged",
                        "consumer": consumer,
                        "ack_receipt": receipt,
                        "acknowledged_at": now,
                        "updated_at": now,
                    }
                ),
            )

    def close(
        self,
        handoff_id: str,
        consumer: Consumer,
        disposition: AlphaDisposition,
        receipt: dict[str, Any],
        *,
        current_generation: int | None,
        test_enrollment: bool,
        now: datetime,
    ) -> Handoff:
        with self._lock:
            data = self._load()
            h = self._get(data, handoff_id)
            if not check_close(
                h,
                consumer,
                disposition,
                receipt,
                current_generation=current_generation,
                test_enrollment=test_enrollment,
            ):
                return h
            return self._put(
                data,
                h.model_copy(
                    update={
                        "status": "closed",
                        "disposition": disposition,
                        "close_receipt": receipt,
                        "closed_at": now,
                        "updated_at": now,
                    }
                ),
            )

    def block(self, handoff_id: str, reason: str, *, now: datetime) -> Handoff:
        with self._lock:
            data = self._load()
            h = self._get(data, handoff_id)
            check_block(h, reason)
            return self._put(
                data,
                h.model_copy(
                    update={"status": "blocked", "blocked_reason": reason, "updated_at": now}
                ),
            )


__all__ = ["HandoffStore", "HandoffStoreLike"]
