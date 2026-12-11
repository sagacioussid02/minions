"""Diagnosis records: interface and in-memory backend (self-healing-ops D5).

Kept apart from incidents (migration ``0035_incident_diagnoses.sql``) so the
sweep and the issue publisher, which save whole incidents, can never write
over a diagnosis that finished in between.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal, Protocol

from minions.incidents.models import SEVERITY_RANK, Incident

DiagnosisState = Literal["running", "done", "needs_human", "failed"]

MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=30)  # also how long a crashed "running" claim is held


@dataclass
class DiagnosisRecord:
    incident_id: str
    state: DiagnosisState
    started_at: datetime
    attempts: int = 0
    cost_usd: float = 0.0
    finished_at: datetime | None = None
    result: dict[str, object] = field(default_factory=dict)  # private
    error: str | None = None  # private
    posted_at: datetime | None = None


def claimable(rec: DiagnosisRecord | None, now: datetime) -> bool:
    """Never tried; or failed/crashed long enough ago and under the attempt cap."""
    if rec is None:
        return True
    if rec.attempts >= MAX_ATTEMPTS or rec.state in ("done", "needs_human"):
        return False
    return now - rec.started_at >= RETRY_AFTER


class DiagnosisStore(Protocol):
    def claim(
        self, candidates: list[Incident], now: datetime, reserve_usd: float
    ) -> DiagnosisRecord | None:
        """Atomically take the most severe claimable incident among
        ``candidates``: state ``running``, one more attempt, ``reserve_usd``
        added to its cost. None when nothing is claimable."""
        ...

    def get(self, incident_id: str) -> DiagnosisRecord | None: ...

    def finish(self, rec: DiagnosisRecord) -> None:
        """Write the outcome (state, result, error, cost, finished_at)."""
        ...

    def finish_with_attempts(self, rec: DiagnosisRecord) -> None:
        """``finish``, and also write ``attempts`` (a provider outage gives one back)."""
        ...

    def spent_since(self, since: datetime) -> float: ...

    def unposted(self) -> list[DiagnosisRecord]:
        """Finished (done or needs_human) and not yet posted."""
        ...

    def mark_posted(self, incident_id: str, now: datetime) -> None: ...


def by_severity(candidates: list[Incident]) -> list[Incident]:
    return sorted(candidates, key=lambda i: (-SEVERITY_RANK[i.severity], i.first_seen))


class InMemoryDiagnosisStore:
    def __init__(self) -> None:
        self._rows: dict[str, DiagnosisRecord] = {}

    def claim(
        self, candidates: list[Incident], now: datetime, reserve_usd: float
    ) -> DiagnosisRecord | None:
        for inc in by_severity(candidates):
            key = str(inc.id)
            rec = self._rows.get(key)
            if not claimable(rec, now):
                continue
            new = DiagnosisRecord(
                incident_id=key,
                state="running",
                started_at=now,
                attempts=(rec.attempts if rec else 0) + 1,
                cost_usd=(rec.cost_usd if rec else 0.0) + reserve_usd,
            )
            self._rows[key] = new
            return copy.deepcopy(new)
        return None

    def get(self, incident_id: str) -> DiagnosisRecord | None:
        rec = self._rows.get(incident_id)
        return copy.deepcopy(rec) if rec else None

    def finish(self, rec: DiagnosisRecord) -> None:
        self._rows[rec.incident_id] = copy.deepcopy(rec)

    def finish_with_attempts(self, rec: DiagnosisRecord) -> None:
        self._rows[rec.incident_id] = copy.deepcopy(rec)

    def spent_since(self, since: datetime) -> float:
        return sum(r.cost_usd for r in self._rows.values() if r.started_at >= since)

    def unposted(self) -> list[DiagnosisRecord]:
        return [
            copy.deepcopy(r)
            for r in self._rows.values()
            if r.state in ("done", "needs_human") and r.posted_at is None
        ]

    def mark_posted(self, incident_id: str, now: datetime) -> None:
        self._rows[incident_id].posted_at = now
