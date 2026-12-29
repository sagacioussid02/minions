"""Window correction store backend selector. Same pattern as ``sprint_audit/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.window_corrections.store import WindowCorrectionStore, WindowCorrectionStoreLike

DEFAULT_JSON_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "local" / "sprint_window_corrections.json"
)


def make_window_correction_store(
    json_path: Path = DEFAULT_JSON_PATH,
) -> WindowCorrectionStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.window_corrections.store_postgres import PostgresWindowCorrectionStore

        return PostgresWindowCorrectionStore()
    guard_store_fallback("window_corrections", backend="json", reason=fallback_reason(backend))
    return WindowCorrectionStore(json_path)
