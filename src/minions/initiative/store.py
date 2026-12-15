"""Initiative store interface and the JSON backend (openspec crew-initiative).

Same split as every domain store: this module (interface + JSON),
``store_postgres.py``, and ``store_factory.py`` to pick per env. Always go
through the factory.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from minions.initiative.models import (
    FILED_STATES,
    IN_FLIGHT_STATES,
    OPEN_STATES,
    OUTCOME_STATES,
    InitiativeError,
    InitiativeItem,
    InitiativePause,
    ItemState,
)

# A declined signature is not proposed again for this long (design §7).
COOL_OFF_DAYS = 30
_TERMINAL: tuple[ItemState, ...] = (*OUTCOME_STATES, "dropped", "deferred")


class InitiativeStoreLike(Protocol):
    def save(self, item: InitiativeItem) -> InitiativeItem:
        """Record a new item. Refuses a second open item with the same signature."""
        ...

    def get(self, item_id: UUID) -> InitiativeItem | None: ...

    def update(
        self,
        item_id: UUID,
        *,
        state: ItemState,
        reason: str | None = None,
        pr_url: str | None = None,
        decision_id: str | None = None,
        issue_ref: str | None = None,
        now: datetime | None = None,
    ) -> InitiativeItem | None:
        """Move an item to ``state``; terminal states stamp ``resolved_at``."""
        ...

    def list_for_project(
        self, tenant_id: str, project: str, limit: int = 50
    ) -> list[InitiativeItem]:
        """Newest first."""
        ...

    def open_signatures(self, tenant_id: str, project: str) -> set[str]: ...

    def cooled_signatures(
        self, tenant_id: str, project: str, now: datetime | None = None
    ) -> set[str]:
        """Signatures the owner declined within the cool-off window."""
        ...

    def count_in_flight(self, tenant_id: str, project: str) -> int: ...

    def count_filed_since(self, tenant_id: str, since: datetime, project: str | None = None) -> int:
        """Items filed since ``since``, for the weekly (project) and daily (tenant) caps."""
        ...

    def recent_outcomes(
        self, tenant_id: str, project: str, limit: int = 10
    ) -> list[InitiativeItem]:
        """The latest merged / declined / reverted items, newest first."""
        ...

    def pause(self, pause: InitiativePause) -> InitiativePause: ...

    def resume(self, tenant_id: str, project: str) -> bool:
        """Lift a pause; False when the project wasn't paused."""
        ...

    def paused(self, tenant_id: str, project: str) -> InitiativePause | None: ...


def is_terminal(state: ItemState) -> bool:
    return state in _TERMINAL


class InitiativeStore:
    """JSON backend: ``data/local/initiative.json`` by default."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"items": [], "pauses": []}
        raw = json.loads(self.path.read_text() or "{}")
        return {"items": raw.get("items", []), "pauses": raw.get("pauses", [])}

    def _items(self) -> list[InitiativeItem]:
        return [InitiativeItem.model_validate(r) for r in self._load()["items"]]

    def _write(self, items: list[InitiativeItem], pauses: list[InitiativePause]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "items": [i.model_dump(mode="json") for i in items],
                    "pauses": [p.model_dump(mode="json") for p in pauses],
                },
                indent=2,
            )
        )

    def _pauses(self) -> list[InitiativePause]:
        return [InitiativePause.model_validate(r) for r in self._load()["pauses"]]

    def _mine(self, tenant_id: str, project: str) -> list[InitiativeItem]:
        return [i for i in self._items() if i.tenant_id == tenant_id and i.project == project]

    def save(self, item: InitiativeItem) -> InitiativeItem:
        items = self._items()
        if item.state in OPEN_STATES and any(
            i.tenant_id == item.tenant_id
            and i.project == item.project
            and i.signature == item.signature
            and i.state in OPEN_STATES
            for i in items
        ):
            raise InitiativeError(f"an open item already holds signature {item.signature}")
        items.append(item)
        self._write(items, self._pauses())
        return item

    def get(self, item_id: UUID) -> InitiativeItem | None:
        return next((i for i in self._items() if i.id == item_id), None)

    def update(
        self,
        item_id: UUID,
        *,
        state: ItemState,
        reason: str | None = None,
        pr_url: str | None = None,
        decision_id: str | None = None,
        issue_ref: str | None = None,
        now: datetime | None = None,
    ) -> InitiativeItem | None:
        items = self._items()
        for i in items:
            if i.id == item_id:
                i.state = state
                i.reason = reason if reason is not None else i.reason
                i.pr_url = pr_url or i.pr_url
                i.decision_id = decision_id or i.decision_id
                i.issue_ref = issue_ref or i.issue_ref
                if is_terminal(state):
                    i.resolved_at = now or datetime.now(UTC)
                self._write(items, self._pauses())
                return i
        return None

    def list_for_project(
        self, tenant_id: str, project: str, limit: int = 50
    ) -> list[InitiativeItem]:
        mine = sorted(self._mine(tenant_id, project), key=lambda i: i.created_at, reverse=True)
        return mine[:limit]

    def open_signatures(self, tenant_id: str, project: str) -> set[str]:
        return {i.signature for i in self._mine(tenant_id, project) if i.state in OPEN_STATES}

    def cooled_signatures(
        self, tenant_id: str, project: str, now: datetime | None = None
    ) -> set[str]:
        cutoff = (now or datetime.now(UTC)) - timedelta(days=COOL_OFF_DAYS)
        return {
            i.signature
            for i in self._mine(tenant_id, project)
            if i.state == "closed_by_owner" and i.resolved_at is not None and i.resolved_at > cutoff
        }

    def count_in_flight(self, tenant_id: str, project: str) -> int:
        return sum(1 for i in self._mine(tenant_id, project) if i.state in IN_FLIGHT_STATES)

    def count_filed_since(self, tenant_id: str, since: datetime, project: str | None = None) -> int:
        return sum(
            1
            for i in self._items()
            if i.tenant_id == tenant_id
            and (project is None or i.project == project)
            and i.state in FILED_STATES
            and i.created_at >= since
        )

    def recent_outcomes(
        self, tenant_id: str, project: str, limit: int = 10
    ) -> list[InitiativeItem]:
        done = [
            i
            for i in self._mine(tenant_id, project)
            if i.state in OUTCOME_STATES and i.resolved_at is not None
        ]
        done.sort(key=lambda i: i.resolved_at or i.created_at, reverse=True)
        return done[:limit]

    def pause(self, pause: InitiativePause) -> InitiativePause:
        pauses = [
            p
            for p in self._pauses()
            if not (p.tenant_id == pause.tenant_id and p.project == pause.project)
        ]
        pauses.append(pause)
        self._write(self._items(), pauses)
        return pause

    def resume(self, tenant_id: str, project: str) -> bool:
        pauses = self._pauses()
        kept = [p for p in pauses if not (p.tenant_id == tenant_id and p.project == project)]
        if len(kept) == len(pauses):
            return False
        self._write(self._items(), kept)
        return True

    def paused(self, tenant_id: str, project: str) -> InitiativePause | None:
        return next(
            (p for p in self._pauses() if p.tenant_id == tenant_id and p.project == project),
            None,
        )
