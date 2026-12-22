"""Direction store backend selector. Same pattern as ``lanes/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.direction.store import DirectionStore, DirectionStoreLike

DEFAULT_JSON_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "local" / "project_directions.json"
)


def make_direction_store(json_path: Path = DEFAULT_JSON_PATH) -> DirectionStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.direction.store_postgres import PostgresDirectionStore

        return PostgresDirectionStore()
    guard_store_fallback("direction", backend="json", reason=fallback_reason(backend))
    return DirectionStore(json_path)
