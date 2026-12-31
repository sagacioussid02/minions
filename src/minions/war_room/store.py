"""War room store interface and the JSON backend (openspec war-room-mode D1).

Same split as every domain store: this module (interface + JSON),
``store_postgres.py``, and ``store_factory.py`` to pick per env. Always go
through the factory.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID

from minions.war_room.models import WarRoom, WarRoomError


class WarRoomStoreLike(Protocol):
    def live(self, tenant_id: str, now: datetime | None = None) -> WarRoom | None:
        """The tenant's live war room (active and inside its time box), if any."""
        ...

    def declare(self, room: WarRoom) -> WarRoom:
        """Save a new active war room; refuses a second active one (D1)."""
        ...

    def end(self, tenant_id: str, reason: str, now: datetime | None = None) -> WarRoom | None:
        """End the tenant's active war room; returns it, or None if none was active."""
        ...

    def recent(self, tenant_id: str, limit: int = 10) -> list[WarRoom]: ...

    # ---- the sweep (chunk 3): unscoped, it spans tenants ----

    def active_all(self) -> list[WarRoom]:
        """Every room still marked active, expired ones included."""
        ...

    def end_room(self, room_id: UUID, reason: str, ended_at: datetime) -> WarRoom | None:
        """End one room if it is still active; None when it already ended."""
        ...

    def mark(
        self,
        room_id: UUID,
        *,
        last_digest_at: datetime | None = None,
        last_replan_at: datetime | None = None,
    ) -> None:
        """Record that a digest went out / a re-plan was queued."""
        ...


def _end_expired(room: WarRoom, now: datetime) -> WarRoom:
    """An active row past its time box is recorded as ended when touched."""
    if room.status == "active" and room.ends_at <= now:
        room.status = "ended"
        room.ended_at = room.ends_at
        room.end_reason = "time box ran out"
    return room


class WarRoomStore:
    """JSON backend: ``data/local/war_rooms.json`` by default."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> list[WarRoom]:
        if not self.path.exists():
            return []
        return [WarRoom.model_validate(r) for r in json.loads(self.path.read_text() or "[]")]

    def _save(self, rooms: list[WarRoom]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([r.model_dump(mode="json") for r in rooms], indent=2))

    def live(self, tenant_id: str, now: datetime | None = None) -> WarRoom | None:
        now = now or datetime.now(UTC)
        for r in self._load():
            if r.tenant_id == tenant_id and r.is_live(now):
                return r
        return None

    def declare(self, room: WarRoom) -> WarRoom:
        rooms = [_end_expired(r, room.created_at) for r in self._load()]
        if any(r.tenant_id == room.tenant_id and r.status == "active" for r in rooms):
            raise WarRoomError("a war room is already live; end it before declaring another")
        rooms.append(room)
        self._save(rooms)
        return room

    def end(self, tenant_id: str, reason: str, now: datetime | None = None) -> WarRoom | None:
        now = now or datetime.now(UTC)
        rooms = self._load()
        ended: WarRoom | None = None
        for r in rooms:
            if r.tenant_id == tenant_id and r.status == "active":
                r.status, r.ended_at, r.end_reason = "ended", now, reason
                ended = r
        if ended is not None:
            self._save(rooms)
        return ended

    def recent(self, tenant_id: str, limit: int = 10) -> list[WarRoom]:
        rooms = [r for r in self._load() if r.tenant_id == tenant_id]
        return sorted(rooms, key=lambda r: r.created_at, reverse=True)[:limit]

    def active_all(self) -> list[WarRoom]:
        return [r for r in self._load() if r.status == "active"]

    def end_room(self, room_id: UUID, reason: str, ended_at: datetime) -> WarRoom | None:
        rooms = self._load()
        for r in rooms:
            if r.id == room_id and r.status == "active":
                r.status, r.ended_at, r.end_reason = "ended", ended_at, reason
                self._save(rooms)
                return r
        return None

    def mark(
        self,
        room_id: UUID,
        *,
        last_digest_at: datetime | None = None,
        last_replan_at: datetime | None = None,
    ) -> None:
        rooms = self._load()
        for r in rooms:
            if r.id == room_id:
                r.last_digest_at = last_digest_at or r.last_digest_at
                r.last_replan_at = last_replan_at or r.last_replan_at
        self._save(rooms)
