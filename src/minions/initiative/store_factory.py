"""Initiative store backend selector. Same pattern as ``war_room/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.initiative.store import InitiativeStore, InitiativeStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "initiative.json"


def make_initiative_store(json_path: Path = DEFAULT_JSON_PATH) -> InitiativeStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.initiative.store_postgres import PostgresInitiativeStore

        return PostgresInitiativeStore()
    guard_store_fallback("initiative", backend="json", reason=fallback_reason(backend))
    return InitiativeStore(json_path)
