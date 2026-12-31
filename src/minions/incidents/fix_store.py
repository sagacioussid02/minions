"""Incident fix records: interface and in-memory backend (self-healing-ops D6).

One row per incident whose diagnosis proposed a fix (migration
``0036_incident_fixes.sql``). See ``incidents/fix.py`` for the flow.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Protocol

FixState = Literal["proposed", "running", "opened", "rejected", "declined", "no_test", "failed"]

MAX_FIX_ATTEMPTS = 2
FIX_RETRY_AFTER = timedelta(minutes=30)  # also how long a crashed "running" claim is held


@dataclass
class FixRecord:
    incident_id: str
    decision_id: str
    state: FixState
    created_at: datetime
    attempts: int = 0
    cost_usd: float = 0.0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    pr_number: int | None = None
    error: str | None = None  # private


def fix_claimable(rec: FixRecord, now: datetime) -> bool:
    """Approved and never run; or failed/crashed long enough ago and under
    the attempt cap. (Whether the Decision is approved is the caller's check.)"""
    if rec.state == "proposed":
        return True
    if rec.state not in ("running", "failed") or rec.attempts >= MAX_FIX_ATTEMPTS:
        return False
    return rec.started_at is None or now - rec.started_at >= FIX_RETRY_AFTER


class FixStore(Protocol):
    def propose(self, rec: FixRecord) -> bool:
        """Insert a ``proposed`` row. False when the incident already has one."""
        ...

    def get(self, incident_id: str) -> FixRecord | None: ...

    def pending(self) -> list[FixRecord]:
        """Rows that may still run: proposed, running, failed (under the cap)."""
        ...

    def claim(self, incident_id: str, now: datetime, reserve_usd: float) -> FixRecord | None:
        """Atomically mark a claimable row ``running``: one more attempt,
        ``reserve_usd`` added to its cost. None when another run has it."""
        ...

    def finish(self, rec: FixRecord) -> None:
        """Write the outcome (state, cost, finished_at, pr_number, error)."""
        ...

    def spent_since(self, since: datetime) -> float: ...


class InMemoryFixStore:
    def __init__(self) -> None:
        self._rows: dict[str, FixRecord] = {}

    def propose(self, rec: FixRecord) -> bool:
        if rec.incident_id in self._rows:
            return False
        self._rows[rec.incident_id] = copy.deepcopy(rec)
        return True

    def get(self, incident_id: str) -> FixRecord | None:
        rec = self._rows.get(incident_id)
        return copy.deepcopy(rec) if rec else None

    def pending(self) -> list[FixRecord]:
        return [
            copy.deepcopy(r)
            for r in self._rows.values()
            if r.state == "proposed"
            or (r.state in ("running", "failed") and r.attempts < MAX_FIX_ATTEMPTS)
        ]

    def claim(self, incident_id: str, now: datetime, reserve_usd: float) -> FixRecord | None:
        rec = self._rows.get(incident_id)
        if rec is None or not fix_claimable(rec, now):
            return None
        rec.state, rec.started_at, rec.finished_at = "running", now, None
        rec.attempts += 1
        rec.cost_usd += reserve_usd
        return copy.deepcopy(rec)

    def finish(self, rec: FixRecord) -> None:
        self._rows[rec.incident_id] = copy.deepcopy(rec)

    def spent_since(self, since: datetime) -> float:
        return sum(
            r.cost_usd
            for r in self._rows.values()
            if r.started_at is not None and r.started_at >= since
        )
