"""Alpha hand-off store backend selector. Same pattern as ``startup.store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.startup.handoff_store import HandoffStore, HandoffStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "startup_handoff.json"


def make_handoff_store(json_path: Path = DEFAULT_JSON_PATH) -> HandoffStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.startup.handoff_store_postgres import PostgresHandoffStore

        return PostgresHandoffStore()
    guard_store_fallback("startup_handoff", backend="json", reason=fallback_reason(backend))
    return HandoffStore(json_path)
