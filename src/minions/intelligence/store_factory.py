"""Intelligence store backend selector. Same pattern as ``sprint_audit/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.intelligence.store import IntelligenceStore, IntelligenceStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "intelligence.json"


def make_intelligence_store(json_path: Path = DEFAULT_JSON_PATH) -> IntelligenceStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.intelligence.store_postgres import PostgresIntelligenceStore

        return PostgresIntelligenceStore()
    guard_store_fallback("intelligence", backend="json", reason=fallback_reason(backend))
    return IntelligenceStore(json_path)
