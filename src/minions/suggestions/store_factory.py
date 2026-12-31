"""Suggestion pass store backend selector. Same pattern as ``kpis/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.suggestions.store import PassStore, PassStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "pe_suggestions.json"


def make_pass_store(json_path: Path = DEFAULT_JSON_PATH) -> PassStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.suggestions.store_postgres import PostgresPassStore

        return PostgresPassStore()
    guard_store_fallback("pe_suggestions", backend="json", reason=fallback_reason(backend))
    return PassStore(json_path)
