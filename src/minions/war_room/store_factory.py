"""War room store backend selector. Same pattern as ``questions/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.war_room.store import WarRoomStore, WarRoomStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "war_rooms.json"


def make_war_room_store(json_path: Path = DEFAULT_JSON_PATH) -> WarRoomStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.war_room.store_postgres import PostgresWarRoomStore

        return PostgresWarRoomStore()
    guard_store_fallback("war_room", backend="json", reason=fallback_reason(backend))
    return WarRoomStore(json_path)
