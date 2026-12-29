"""Settings store backend selector. Same pattern as ``direction/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.settings.store import SettingsStore, SettingsStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "project_settings.json"


def make_settings_store(json_path: Path = DEFAULT_JSON_PATH) -> SettingsStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.settings.store_postgres import PostgresSettingsStore

        return PostgresSettingsStore()
    guard_store_fallback("settings", backend="json", reason=fallback_reason(backend))
    return SettingsStore(json_path)
