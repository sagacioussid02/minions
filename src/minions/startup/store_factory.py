"""Startup store backend selector. Same pattern as ``sprint_audit/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.startup.store import StartupStore, StartupStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "startup.json"


def make_startup_store(json_path: Path = DEFAULT_JSON_PATH) -> StartupStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.startup.store_postgres import PostgresStartupStore

        return PostgresStartupStore()
    guard_store_fallback("startup", backend="json", reason=fallback_reason(backend))
    return StartupStore(json_path)
