"""Run store backend selector. Same pattern as ``baseline/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.runs.store import RunStore, RunStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "runs.json"


def make_run_store(json_path: Path = DEFAULT_JSON_PATH) -> RunStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.runs.store_postgres import PostgresRunStore

        return PostgresRunStore()
    guard_store_fallback("runs", backend="json", reason=fallback_reason(backend))
    return RunStore(json_path)
