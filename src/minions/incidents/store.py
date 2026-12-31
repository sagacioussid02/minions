"""Incident store interface and the in-memory backend (self-healing-ops D3).

As with the job queue there is no JSON backend: incidents come from the
``jobs`` table, which only exists in Postgres. The in-memory store backs the
tests and local commands; ``store_factory`` picks.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Protocol

from minions.incidents.models import Incident


class IncidentStore(Protocol):
    def list_recent(self, since: datetime) -> list[Incident]:
        """Every unresolved incident, plus those resolved after ``since``
        (for regressions), with their impacts."""
        ...

    def save(self, incident: Incident) -> None:
        """Insert or replace the incident and its impacts."""
        ...


class InMemoryIncidentStore:
    def __init__(self) -> None:
        self._rows: dict[str, Incident] = {}

    def list_recent(self, since: datetime) -> list[Incident]:
        return [
            copy.deepcopy(i)
            for i in self._rows.values()
            if i.status != "resolved" or (i.resolved_at is not None and i.resolved_at >= since)
        ]

    def save(self, incident: Incident) -> None:
        self._rows[str(incident.id)] = copy.deepcopy(incident)

    def all(self) -> list[Incident]:
        return [copy.deepcopy(i) for i in self._rows.values()]
