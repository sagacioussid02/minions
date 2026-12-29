"""Retro store backend selector. Same pattern as ``intelligence/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.retro.store import RetroStore, RetroStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "retros.json"


def make_retro_store(json_path: Path = DEFAULT_JSON_PATH) -> RetroStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.retro.store_postgres import PostgresRetroStore

        return PostgresRetroStore()
    guard_store_fallback("retros", backend="json", reason=fallback_reason(backend))
    return RetroStore(json_path)
