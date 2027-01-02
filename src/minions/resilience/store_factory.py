"""Concern store backend selector (team-resilience D3; 3-file pattern)."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.resilience.store import ConcernStore, JsonConcernStore


def make_concern_store(path: Path | None = None) -> ConcernStore:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.resilience.store_postgres import PostgresConcernStore

        return PostgresConcernStore()
    guard_store_fallback("resilience_concerns", backend="json", reason=fallback_reason(backend))
    root = Path(__file__).resolve().parents[3]
    return JsonConcernStore(path or root / "data" / "local" / "resilience_concerns.json")
